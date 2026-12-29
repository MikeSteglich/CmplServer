""" Command lines that run cmpl for a problem without access to the server

    Models may read files (%include, %data) and pass options to solvers that write files. With bubblewrap cmpl and the
    solvers therefore only see the working directory of the problem (/work), CMPL (/cmpl) and the system libraries,
    both read-only. They have no network and see no other processes. """

import os
import shutil
import subprocess
import sys

from .errors import ServerException

ENVIRONMENT = {'LANG': 'C.UTF-8', 'LC_NUMERIC': 'C'}


def command(conf, directory, arguments, cores=None):
    """ (command line, environment) - directory: working directory of the problem """
    home = conf['cmplHome']
    if conf['sandbox'] == 'bwrap':
        env = {**ENVIRONMENT, 'PATH': '/usr/bin:/bin', 'HOME': '/work/_tmp', 'TMPDIR': '/tmp', 'CMPLHOME': '/cmpl/'}
        cmd = ['bwrap', '--unshare-all', '--unshare-user', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
               '--ro-bind', '/usr', '/usr']
        for d in ('/bin', '/lib', '/lib64', '/lib32', '/sbin'):
            if os.path.islink(d):
                cmd += ['--symlink', os.readlink(d), d]
            elif os.path.isdir(d):
                cmd += ['--ro-bind', d, d]
        cmd += ['--ro-bind-try', '/etc/ld.so.cache', '/etc/ld.so.cache', '--ro-bind', home, '/cmpl',
                '--bind', directory, '/work', '--bind', os.path.join(directory, '_tmp'), '/tmp',
                '--proc', '/proc', '--dev', '/dev', '--chdir', '/work', '--',
                # within the user namespace of bwrap, so that only the processes of this problem count
                'prlimit', f"--nproc={int(conf['maxProcesses'])}", '--', '/cmpl/bin/cmpl', *arguments]
    else:
        env = {**ENVIRONMENT, 'PATH': os.environ.get('PATH', os.defpath), 'HOME': os.path.join(directory, '_tmp'),
               'TMPDIR': os.path.join(directory, '_tmp'), 'CMPLHOME': home + os.sep}
        cmd = [os.path.join(home, 'bin', 'cmpl'), *arguments]
    env['OPENBLAS_NUM_THREADS'] = str(conf['solverThreads'])
    if sys.platform.startswith('linux'):
        # limits by wrapper programs: code between fork and exec is not safe in a process with threads
        mb = 1024 * 1024
        cmd = ['prlimit', f"--as={int(conf['maxMemory']) * mb}", f"--fsize={int(conf['maxDisk']) * mb}", '--core=0',
               '--nofile=1024', '--', *cmd]
        # if the memory of the service is used up (MemoryMax), the system ends a solver and not the server
        cmd = ['choom', '-n', '500', '--', *cmd]
        if cores:
            cmd = ['taskset', '-c', ','.join(map(str, cores)), *cmd]
    return cmd, env


def check(conf, directory):
    """ runs cmpl once - its version; an error stops the start of the server, e.g. if the system forbids bwrap """
    os.makedirs(os.path.join(directory, '_tmp'), exist_ok=True)
    cmd, env = command(conf, directory, ['-v', '-h'])
    if not shutil.which(cmd[0]):
        raise ServerException(f'{cmd[0]} is not installed')
    try:
        r = subprocess.run(cmd, env=env, cwd=directory, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        raise ServerException('cmpl does not answer')
    for line in r.stdout.splitlines():
        if line.startswith('CMPL version:'):
            if ' -cmsg-xml ' not in r.stdout:
                raise ServerException('this cmpl is too old for the server, it does not write its results as JSON - '
                                      'update cmpl, see deploy/README.md')
            return line.split(':', 1)[1].strip()
    hint = ' - Ubuntu 23.10 and later need an AppArmor profile for bwrap, see deploy/README.md' \
        if conf['sandbox'] == 'bwrap' and 'bwrap' in r.stderr else ''
    raise ServerException(f'cmpl cannot be started: {(r.stderr or r.stdout).strip()}{hint}')

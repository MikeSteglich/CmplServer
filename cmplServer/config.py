""" configuration of the server: confs/cmplServer.yml or $CMPLSERVER_CONF_DIR/cmplServer.yml """

import os
import shutil

import yaml

from .errors import ServerException

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# solvers offered by the server, if their programs are installed (cmpl.opt)
SOLVERS = ['HIGHS', 'SCIP', 'CBC', 'GLPK', 'CPLEX', 'GUROBI']

DEFAULTS = {
    'cmplHome': None,               # default: $CMPLHOME
    'solvers': ['HIGHS', 'SCIP', 'CBC', 'GLPK'],
    'solverThreads': 2,             # cores per problem
    'maxProblems': None,            # problems solved at the same time, default: cores / solverThreads
    'maxQueueSize': 50,             # open (waiting or running) problems of all keys
    'maxOpenProblemsPerKey': 3,
    'maxRunTime': 600,              # seconds
    'maxMemory': 4096,              # MB per process
    'maxProcesses': 100,            # processes and threads per problem
    # limits of the service with all problems, only read by deploy/setupServer.sh for the systemd unit
    'totalMemory': None,            # e.g. 12G or 60%, default: 75%
    'totalProcesses': None,         # default: 200 + 100 per problem solved at the same time
    'maxDisk': 512,                 # MB per problem
    'maxRequestSize': 20,           # MB
    'maxOutputSize': 5,             # MB, output of cmpl and the solver
    'maxResultSize': 100,           # MB, solution and exported files
    'maxInactivityTime': 3600,      # seconds until results that have not been fetched are deleted
    'keepFetched': 60,              # seconds until fetched results are deleted
    'maxPollingPause': 120,         # seconds without a request of the client until an open problem is cancelled
    'serviceInterval': 30,
    'sandbox': 'bwrap',             # bwrap or none
    'authentication': True,
    'apiKeyFile': None,
    'corsOrigins': [],
    'docs': False,
    'logPath': None,
    'logMaxBytes': 5000000,
    'logBackupCount': 5,
    'debugging': False,
}


def confDir():
    return os.environ.get('CMPLSERVER_CONF_DIR') or os.path.join(PROJECT, 'confs')


def cores():
    if hasattr(os, 'sched_getaffinity'):
        return sorted(os.sched_getaffinity(0))
    return list(range(os.cpu_count() or 1))


def loadConfig(path=None, **overrides):
    path = path or os.path.join(confDir(), 'cmplServer.yml')
    values = {}
    if os.path.isfile(path):
        with open(path, encoding='utf-8') as f:
            values = yaml.safe_load(f) or {}
    values.update(overrides)

    unknown = set(values) - set(DEFAULTS)
    if unknown:
        raise ServerException(f'{path}: unknown settings {", ".join(sorted(unknown))}')
    conf = {**DEFAULTS, **{k: v for k, v in values.items() if v is not None}}

    conf['apiKeyFile'] = conf['apiKeyFile'] or os.path.join(confDir(), 'apiKeys.yml')
    conf['logPath'] = conf['logPath'] or os.environ.get('CMPLSERVER_LOG_DIR') or os.path.join(PROJECT, 'logs')

    home = conf['cmplHome'] or os.environ.get('CMPLHOME')
    if not home or not os.path.isfile(os.path.join(home, 'bin', 'cmpl')):
        raise ServerException('CMPL not found - set cmplHome in cmplServer.yml or the environment variable CMPLHOME')
    conf['cmplHome'] = os.path.realpath(home)

    if conf['sandbox'] not in ('bwrap', 'none'):
        raise ServerException(f"sandbox: {conf['sandbox']} is not possible, only bwrap or none")
    if conf['sandbox'] == 'bwrap' and not shutil.which('bwrap'):
        raise ServerException('bubblewrap (bwrap) is not installed. Without it models can read and write files of the '
                              'server. Only for development: sandbox: none')

    conf['solverThreads'] = max(1, min(int(conf['solverThreads']), len(cores())))
    conf['maxProblems'] = int(conf['maxProblems'] or max(1, len(cores()) // conf['solverThreads']))
    conf['solvers'] = installedSolvers(conf['cmplHome'], [s.upper() for s in conf['solvers']])
    if not conf['solvers']:
        raise ServerException(f"no solver found in {conf['cmplHome']}")
    return conf


def installedSolvers(home, wanted):
    """ solvers of cmpl.opt whose program exists - the paths are relative to the folder of cmpl """
    result = []
    binDir = os.path.join(home, 'bin')
    with open(os.path.join(binDir, 'cmpl.opt'), encoding='utf-8') as f:
        for line in f:
            parts = line.split(None, 1)
            if len(parts) == 2 and parts[0].upper() in wanted and parts[0].upper() in SOLVERS \
                    and os.path.isfile(os.path.join(binDir, parts[1].strip())):
                result.append(parts[0].upper())
    return result

""" Queue of the problems and the threads that solve them, each problem in cmpl processes of its own """

import atexit
import codecs
import json
import os
import queue
import re
import select
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import uuid

from . import sandbox
from .config import cores
from .errors import RequestException
from .problem import MESSAGES, MESSAGES_XML, RESULT_DIR, SOLUTION, SOLUTION_XML, Problem
from .versions import splitBuild

OPEN = ('waiting', 'running')
MB = 1024 * 1024
TMP_PREFIX = 'cmplServer_'
SOLVER_LOGS = {'Highs.log', 'HiGHS.log'}    # written by the solvers into the working directory


class Job:
    """ status   waiting, running and as end: solution, noSolution (e.g. infeasible), finished (check or export, there
                 is no solution to be expected), error or cancelled
        reason   of an error: cmpl (errors of the model, see messages), timeLimit, diskLimit, resultLimit, internal """

    def __init__(self, problem, owner, maxRunTime):
        self.id = str(uuid.uuid4())
        self.problem = problem
        self.owner = owner
        self.maxRunTime = maxRunTime
        self.status = 'waiting'
        self.reason = None
        self.message = 'the problem is waiting in the queue'
        self.output = ''
        self.outputLimit = False
        self.results = {}               # messages, solution, files
        self.created = self.lastAccess = time.time()
        self.started = self.finished = self.fetched = None
        self.cancelMessage = None       # set: cancel requested

    def toDict(self, offset=None):
        status = self.status            # read once and first: it is set last when the problem ends
        d = {'id': self.id, 'status': status, 'message': self.message}
        if self.reason:
            d['reason'] = self.reason
        if self.started:
            d['runTime'] = round((self.finished or time.time()) - self.started, 3)
        if offset is not None:
            output = self.output
            d['output'] = output[offset:]
            d['outputOffset'] = max(offset, len(output))
        if status not in OPEN:
            d.update(self.results)
        return d


class JobManager:
    def __init__(self, conf, logger):
        self.conf = conf
        self.logger = logger
        self.__jobs = {}
        self.__lock = threading.Lock()
        self.__queue = queue.Queue()
        self.__processes = set()
        self.__stopped = False
        removeOrphanedDirectories()
        self.__tmp = tempfile.mkdtemp(prefix=f'{TMP_PREFIX}{os.getpid()}_')
        atexit.register(self.shutdown)
        self.cmplVersion, self.cmplBuild = splitBuild(sandbox.check(conf, self.__tmp))

        available, n = cores(), conf['solverThreads']
        for i in range(conf['maxProblems']):
            own = [available[(i * n + k) % len(available)] for k in range(n)]
            threading.Thread(target=self.__work, args=(own,), daemon=True).start()
        threading.Thread(target=self.__service, daemon=True).start()

    # ------------------------------------------------------------ used by the requests

    def submit(self, problem: Problem, apiKey, maxRunTime=None):
        limit = min(maxRunTime or apiKey.maxRunTime, apiKey.maxRunTime)
        job = Job(problem, apiKey.name, limit)
        with self.__lock:
            openJobs = [j for j in self.__jobs.values() if j.status in OPEN]
            if len(openJobs) >= self.conf['maxQueueSize']:
                raise RequestException('the server is busy, please try again later', 503)
            if sum(j.owner == apiKey.name for j in openJobs) >= apiKey.maxOpenProblems:
                raise RequestException(f'too many open problems - maximum is {apiKey.maxOpenProblems}', 429)
            self.__jobs[job.id] = job
        self.__queue.put(job)
        return job

    def get(self, id, owner):
        """ the job of a key - a job of another key is reported like an unknown one """
        with self.__lock:
            job = self.__jobs.get(id)
        if job is None or job.owner != owner:
            raise RequestException(f'the problem {id} does not exist', 404)
        job.lastAccess = time.time()
        return job

    def cancel(self, job, message='the problem has been cancelled'):
        with self.__lock:
            if job.status not in OPEN:
                return
            job.cancelMessage = message
            if job.status == 'waiting':
                self.__finish(job, 'cancelled', message)

    def isOpen(self, job):
        return job.status in OPEN

    # ------------------------------------------------------------ solving

    def __finish(self, job, status, message, reason=None, results=None):
        job.message, job.reason = message, reason
        job.results = results or {}
        job.finished = time.time()
        job.problem.files = {}          # not needed any more
        job.status = status             # last: from now on the results are complete
        self.logger.info('problem %s - key %s - %s%s - %.1fs', job.id, job.owner, status,
                         f' ({reason})' if reason else '', job.finished - (job.started or job.finished))

    def __work(self, cores):
        # the thread lives as long as the server: bwrap ends its processes with the thread that has started it
        while True:
            job = self.__queue.get()
            with self.__lock:
                if job.status != 'waiting':
                    continue
                job.status, job.message, job.started = 'running', 'the problem is running', time.time()
            directory = os.path.join(self.__tmp, job.id)
            try:
                os.mkdir(directory, 0o700)
                self.__solve(job, directory, cores)
            except RequestException as e:
                self.__finish(job, 'error', str(e), 'internal')
            except Exception:
                self.logger.exception('problem %s', job.id)
                self.__finish(job, 'error', 'internal error of the server', 'internal')
            finally:
                shutil.rmtree(directory, ignore_errors=True)

    def __solve(self, job, directory, cores):
        problem = job.problem
        problem.write(directory)
        inputs = {problem.aliases.get(n, n) for n in problem.files}
        cmd, env = sandbox.command(self.conf, directory, problem.arguments(), cores)
        process = subprocess.Popen(cmd, env=env, cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        self.__processes.add(process)
        try:
            stop = self.__watch(job, process, directory)
        finally:
            killTree(process)
            process.stdout.close()
            self.__processes.discard(process)

        if stop:
            self.__finish(job, *stop)
            return
        if diskUsage(directory) > self.conf['maxDisk'] * MB:
            self.__finish(job, 'error', f"the files of the problem are larger than {self.conf['maxDisk']} MB", 'diskLimit')
            return
        if os.path.islink(os.path.join(directory, RESULT_DIR)):
            raise RequestException('the folder of the results has been replaced')
        def read(name):
            return readText(os.path.join(directory, name)) or ''

        messages, solution = document(read(MESSAGES)), document(read(SOLUTION))
        if problem.json:
            results = {'messages': problem.namesIn(messages), 'solution': solution}
            size = sum(fileSize(directory, name) for name in (MESSAGES, SOLUTION))
        else:
            # cmpl writes no messages as XML after a fatal error
            results = {'messages': problem.names(read(MESSAGES_XML)), 'solution': problem.names(read(SOLUTION_XML))}
            size = sum(map(len, results.values()))
        files = createdFiles(directory, inputs)
        if size + sum(map(len, files.values())) > self.conf['maxResultSize'] * MB:
            self.__finish(job, 'error', f"the results are larger than {self.conf['maxResultSize']} MB", 'resultLimit')
            return

        results = {k: v for k, v in {**results, 'files': files}.items() if v}
        fatal = [m['text'] for m in (messages or {}).get('messages', []) if m['type'] == 'fatal']
        if messages is None:
            internal = re.search(r'^internal cmpl error: (.*)$', job.output, re.M)
            if internal:
                self.__finish(job, 'error', internal[1], 'cmpl', results)
            else:
                self.__finish(job, 'error', f'cmpl ended unexpectedly (exit code {process.returncode}), see the output',
                              'internal', results)
        elif fatal:
            self.__finish(job, 'error', problem.names(fatal[0]), 'cmpl', results)
        elif messages['status'] == 'error':
            self.__finish(job, 'error', 'cmpl finished with errors', 'cmpl', results)
        elif solution is None:
            self.__finish(job, 'finished', 'cmpl finished, there is no solution to be expected', None, results)
        elif solution['solutions']:
            self.__finish(job, 'solution', 'a solution has been found', None, results)
        else:
            self.__finish(job, 'noSolution', 'no solution has been found', None, results)

    def __watch(self, job, process, directory):
        """ reads the output until cmpl ends - otherwise the arguments of __finish for the reason to stop it """
        decoder = codecs.getincrementaldecoder('utf-8')('replace')
        fd = process.stdout.fileno()
        limit = self.conf['maxOutputSize'] * MB
        pending, nextDisk = '', time.time() + 1
        eof = False
        while True:
            if job.cancelMessage:
                return 'cancelled', job.cancelMessage
            now = time.time()
            if now - job.started > job.maxRunTime:
                return 'error', f'time limit exceeded - the problem has been stopped after {job.maxRunTime}s', 'timeLimit'
            if now > nextDisk:
                nextDisk = now + 1
                if diskUsage(directory) > self.conf['maxDisk'] * MB:
                    return 'error', f"the files of the problem are larger than {self.conf['maxDisk']} MB", 'diskLimit'
            if eof:
                # stdout is closed, but cmpl has not ended yet
                try:
                    process.wait(0.1)
                except subprocess.TimeoutExpired:
                    continue
                return None
            if not select.select([fd], [], [], 0.1)[0]:
                if process.poll() is not None:      # a process left behind keeps stdout open
                    return None
                continue
            data = os.read(fd, 65536)
            eof = not data
            pending += decoder.decode(data, final=eof)
            # complete lines only, because names are replaced; the lines about the internal result files are left out
            end = len(pending) if eof or len(pending) > 65536 else pending.rfind('\n') + 1
            lines, pending = pending[:end], pending[end:]
            text = job.problem.names(''.join(l for l in lines.splitlines(True) if f'{RESULT_DIR}/' not in l))
            if text and not job.outputLimit:
                if len(job.output) + len(text) > limit:
                    job.outputLimit = True
                    text = text[:limit - len(job.output)] + '\n[the rest of the output has been left out]\n'
                job.output += text

    # ------------------------------------------------------------ cleaning up

    def __service(self):
        while True:
            time.sleep(self.conf['serviceInterval'])
            try:
                self.cleanup()
            except Exception:
                self.logger.exception('cleanup')

    def cleanup(self):
        now, c = time.time(), self.conf
        with self.__lock:
            jobs = list(self.__jobs.values())
            for j in jobs:
                if j.status not in OPEN and (now - j.finished > c['maxInactivityTime']
                                             or j.fetched and now - j.fetched > c['keepFetched']):
                    del self.__jobs[j.id]
        for j in jobs:
            if j.status in OPEN and now - j.lastAccess > c['maxPollingPause']:
                self.cancel(j, f"cancelled - the status has not been requested for {c['maxPollingPause']}s")

    def shutdown(self):
        if self.__stopped:
            return
        self.__stopped = True
        for process in list(self.__processes):
            killTree(process)
        shutil.rmtree(self.__tmp, ignore_errors=True)


def readText(path):
    try:
        # not through links - a model could have placed one. A pipe would block without O_NONBLOCK
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding='utf-8', errors='replace') as f:
            return f.read() if stat.S_ISREG(os.fstat(f.fileno()).st_mode) else None
    except OSError:
        return None


def document(text):
    """ content of a JSON document of cmpl, None if it is missing or incomplete """
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else None
    except ValueError:
        return None


def fileSize(directory, name):
    try:
        return os.lstat(os.path.join(directory, name)).st_size
    except OSError:
        return 0


def createdFiles(directory, inputs):
    """ files written by cmpl, e.g. with -m or -solutionCsv: name -> text """
    result = {}
    for root, dirs, names in os.walk(directory):
        if root == directory:
            dirs[:] = [d for d in dirs if not d.startswith('_')]
        for n in names:
            name = os.path.relpath(os.path.join(root, n), directory)
            if name in inputs or n in SOLVER_LOGS or os.path.islink(os.path.join(root, n)):
                continue
            text = readText(os.path.join(root, n))
            if text is not None:
                result[name] = text
    return result


def diskUsage(directory):
    total = 0
    for root, _, names in os.walk(directory):
        for n in names:
            try:
                total += os.lstat(os.path.join(root, n)).st_size
            except OSError:
                pass
    return total


def killTree(process):
    """ ends a process with all its descendants - the solvers run in process groups of their own """
    pids = descendants(process.pid) if process.poll() is None else []
    for pid in [process.pid, *pids] if process.poll() is None else []:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        process.wait(5)
    except subprocess.TimeoutExpired:
        pass


def descendants(root):
    try:
        r = subprocess.run(['ps', '-A', '-o', 'pid=,ppid='], capture_output=True, text=True)
    except OSError:
        return []                       # no further process possible: bwrap ends the others with the first one
    children = {}
    for line in r.stdout.splitlines():
        pid, parent = map(int, line.split())
        children.setdefault(parent, []).append(pid)
    result, todo = [], [root]
    while todo:
        found = children.get(todo.pop(), [])
        result += found
        todo += found
    return result


def removeOrphanedDirectories():
    """ working directories of a server that has crashed: cmplServer_<pid>_* """
    base = tempfile.gettempdir()
    for name in os.listdir(base):
        m = re.match(TMP_PREFIX + r'(\d+)_', name)
        if not m:
            continue
        try:
            os.kill(int(m[1]), 0)
        except ProcessLookupError:
            shutil.rmtree(os.path.join(base, name), ignore_errors=True)
        except OSError:
            pass                        # process of another user

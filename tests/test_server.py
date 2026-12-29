""" Tests of the server with a real cmpl: CMPLHOME=<CMPL with HiGHS and SCIP> python -m pytest tests

    CMPLSERVER_TEST_SANDBOX=none tests without bubblewrap, e.g. on macOS
    CMPL_TEST_CLIENTS=<CMPL>:<other CMPL> tests also with cmpl of other versions as clients """

import glob
import json
import os
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request

import pytest
import uvicorn
import yaml

from cmplServer.apiKeys import hashKey
from cmplServer.config import loadConfig
from cmplServer.errors import RequestException
from cmplServer.jobs import createdFiles
from cmplServer.main import createApp
from cmplServer.problem import Problem, headerLines
from cmplServer.versions import MIN_CLIENT_VERSIONS, checkClient, splitBuild

SANDBOX = os.environ.get('CMPLSERVER_TEST_SANDBOX', 'bwrap')

MODEL = '''%data d.cdat
variables: x[P]: real[0..];
objectives: z: c[]T * x[] -> max;
constraints: k: sum{i in P: x[i]} <= cap;
'''
DATA = '%P set < A B >\n%c[P] < 1 2 >\n%cap < 10 >\n'
INFEASIBLE = 'variables: x: real[0..5];\nobjectives: x->max;\nconstraints: x>=7;\n'
# market split: small, but takes any solver far longer than the tests
HARD = '''parameters: M := 1..6; N := 1..50; { i in M, j in N: a[i,j] := mod(i*7919 + j*104729 + i*j*7907 + i*i*j*j*31, 100); }
variables: x[N]: binary; s[M]: real[0..]; t[M]: real[0..];
objectives: sum{i in M: s[i] + t[i]} -> min;
constraints: { i in M: sum{j in N: a[i,j]*x[j]} + s[i] - t[i] = div(sum{j in N: a[i,j]}, 2); }
'''


class Client:
    def __init__(self, port):
        self.url = f'http://127.0.0.1:{port}/v1/'

    def __call__(self, call, body=None, key='key-a', raw=None, headers=None):
        data = raw if raw is not None else json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.url + call, data, {'Content-Type': 'application/json',
                                                                 **({'X-API-Key': key} if key else {}),
                                                                 **(headers or {})})
        try:
            with urllib.request.urlopen(request) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def solve(self, model, files=None, options=(), key='key-a', **more):
        body = {'model': 'm.cmpl', 'files': {'m.cmpl': model, **(files or {})}, 'options': list(options), **more}
        code, r = self('solve', body, key)
        assert code == 200, r
        return r['id']

    def wait(self, id, key='key-a'):
        while True:
            code, r = self('results', {'id': id, 'outputOffset': 0, 'wait': 1}, key)
            assert code == 200, r
            if r['status'] not in ('waiting', 'running'):
                return r

    def run(self, *args, **kwargs):
        return self.wait(self.solve(*args, **kwargs))


@pytest.fixture(scope='session')
def conf(tmp_path_factory):
    d = tmp_path_factory.mktemp('conf')
    (d / 'secret.txt').write_text('parameters: secret := 1;\n')
    (d / 'keys.yml').write_text(yaml.safe_dump([
        {'name': 'a', 'hash': hashKey('key-a'), 'maxOpenProblems': 10},
        {'name': 'b', 'hash': hashKey('key-b'), 'maxOpenProblems': 1},
        {'name': 'daily', 'hash': hashKey('key-daily'), 'maxRequestsPerDay': 1},
        {'name': 'old', 'hash': hashKey('key-old'), 'expires': '2020-01-01'}]))
    return loadConfig(os.devnull, sandbox=SANDBOX, apiKeyFile=str(d / 'keys.yml'), logPath=str(d), maxProblems=2,
                      solverThreads=1, maxRunTime=60, maxOutputSize=1, maxRequestSize=2, maxDisk=100, keepFetched=2)


@pytest.fixture(scope='session')
def app(conf):
    return createApp(conf)


@pytest.fixture(scope='session')
def client(app):
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level='warning'))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    yield Client(port)
    server.should_exit = True


def solvers():
    r = subprocess.run(['ps', '-A', '-o', 'args='], capture_output=True, text=True).stdout
    return [l for l in r.splitlines() if 'highs' in l.lower() and '--options_file' in l]


# ------------------------------------------------------------------ solving

def testSolution(client):
    r = client.run(MODEL, {'d.cdat': DATA})
    assert r['status'] == 'solution'
    assert 'value="20"' in r['solution'] and '<instanceName>m.cmpl<' in r['solution']
    assert '<generalStatus>normal<' in r['messages']
    assert 'HiGHS' in r['output'] and '_results' not in r['output']
    assert 'files' not in r


def testJson(client):
    assert client('info')[1]['resultFormats'] == ['xml', 'json']
    r = client.run(MODEL, {'d.cdat': DATA}, resultFormat='json')
    assert r['status'] == 'solution' and 'files' not in r and '_results' not in r['output']
    m, s = r['messages'], r['solution']
    assert (m['format'], m['formatVersion'], m['status'], m['messages']) == ('CmplMessages', 2, 'ok', [])
    assert (s['format'], s['formatVersion'], s['status'], s['model']['name']) == ('CmplSolution', 2, 'optimal', 'm.cmpl')
    assert s['solutions'][0]['objectiveValue'] == 20
    assert client.run(INFEASIBLE, resultFormat='json')['solution']['status'] == 'infeasible'
    # names of files outside of the model folder, errors and fatal errors
    r = client.run('%data ../x/d.cdat\nparameters: echo(b);\n', {'../x/d.cdat': '%b < 5 >\n%z[Q] < 1 >\n'}, resultFormat='json')
    e = r['messages']['messages'][0]
    assert r['status'] == 'error' and e['location']['file'] == '../x/d.cdat' and e['location']['line'] == 2, e
    assert e['calledFrom'][0]['file'] == 'm.cmpl' and '_files' not in json.dumps(r)
    r = client.run('%data missing.cdat\n' + INFEASIBLE, resultFormat='json')
    assert (r['status'], r['reason'], r['messages']['messages'][0]['type']) == ('error', 'cmpl', 'fatal')
    assert 'missing.cdat' in r['message']
    # options in the model do not change where the documents are written
    r = client.run('%arg -solution a.json -solution-xml a.xml -cmsg b.json -cmsg-xml b.xml\n' + INFEASIBLE, resultFormat='json')
    assert r['status'] == 'noSolution' and 'files' not in r
    assert client('solve', {'model': 'm', 'files': {'m': ''}, 'resultFormat': 'text'})[0] == 422


def testScip(client):
    r = client.run('variables: x,y: real[0..4];\nobjectives: x+y->max;\nconstraints: x*x+y*y<=8;\n')
    assert r['status'] == 'solution' and '<solverName>SCIP<' in r['solution']
    assert float(r['solution'].split(' value="')[1].split('"')[0]) == pytest.approx(4, abs=1e-4)


def testNoSolution(client):
    assert client.run(INFEASIBLE)['status'] == 'noSolution'


def testModelError(client):
    r = client.run('variables: x: real[0..5];\nobjectives: y->max;\n')
    assert (r['status'], r['reason']) == ('error', 'cmpl')
    assert 'location="m.cmpl:2.13' in r['messages'] and 'solution' not in r


def testCheck(client):
    r = client.run('%display nonZeros\n' + INFEASIBLE, mode='check')
    assert r['status'] == 'finished' and '<generalStatus>normal<' in r['messages']
    assert client.run('variables: x', mode='check')['reason'] == 'cmpl'


def testFolders(client):
    model = '%include sub/con.cmpl\n%data ../data/d.cdat\n%include /abs/e.cmpl\n' + MODEL.split('\n', 1)[1]
    files = {'sub/con.cmpl': '%include deep.cmpl\n', 'sub/deep.cmpl': 'parameters: q := 1;\n', '../data/d.cdat': DATA,
             '/abs/e.cmpl': 'parameters: r := q;\n'}
    r = client.run(model, files)
    assert r['status'] == 'solution', r['output']
    r = client.run(model, {**files, '/abs/e.cmpl': 'parameters: r := unknown;\n'})
    assert 'location="/abs/e.cmpl:1' in r['messages']


def testUnicode(client):
    r = client.run('%data dä.cdat\n' + MODEL.split('\n', 1)[1], {'dä.cdat': DATA.replace(' A ', ' "Köln" ')})
    assert r['status'] == 'solution' and 'x[Köln]' in r['solution']


def testFiles(client):
    r = client.run(MODEL, {'d.cdat': DATA}, ['-solutionCsv', '-solutionAscii', 'out/s.txt'][:1])
    assert r['status'] == 'solution' and list(r['files']) == ['m.csv']
    r = client.run(MODEL, {'d.cdat': DATA}, ['-fm', 'x.mps'])
    assert r['status'] == 'finished' and 'ROWS' in r['files']['x.mps']


def testResultFilesOfModel(client):
    """ the server sets the files for messages and solution, whatever the model says """
    r = client.run('%arg -solution foo.xml -cmsg foo.msg\n' + MODEL, {'d.cdat': DATA})
    assert r['status'] == 'solution' and 'value="20"' in r['solution'] and 'files' not in r


# ------------------------------------------------------------------ course of a problem

def testCancel(client):
    id = client.solve(HARD)
    offset, output = 0, ''
    while 'Running HiGHS' not in output:            # the output arrives while the problem is running
        _, r = client('results', {'id': id, 'outputOffset': offset, 'wait': 5})
        assert r['status'] in ('waiting', 'running'), r
        output += r['output']
        offset = r['outputOffset']
    assert solvers()
    assert client('cancel', {'id': id})[0] == 200
    assert client.wait(id)['status'] == 'cancelled'
    assert not solvers()


def testTimeLimit(client):
    r = client.run(HARD, maxRunTime=2)
    assert (r['status'], r['reason']) == ('error', 'timeLimit') and 2 <= r['runTime'] < 4
    assert not solvers()


def testQueueAndOwner(client):
    first = client.solve(HARD, key='key-b')
    code, r = client('solve', {'model': 'm.cmpl', 'files': {'m.cmpl': HARD}}, 'key-b')
    assert code == 429 and r['status'] == 'error'
    assert client('results', {'id': first}, 'key-a')[0] == 404
    assert client('cancel', {'id': first}, 'key-a')[0] == 404
    others = [client.solve(HARD) for _ in range(2)]
    assert client('results', {'id': others[1]})[1]['status'] == 'waiting'
    client('cancel', {'id': others[1]})
    assert client.wait(others[1])['status'] == 'cancelled'
    client('cancel', {'id': first}, 'key-b')
    client('cancel', {'id': others[0]})
    assert client.wait(first, 'key-b')['status'] == client.wait(others[0])['status'] == 'cancelled'


def testCleanup(client, app):
    id = client.solve(INFEASIBLE)
    client.wait(id)
    assert client.wait(id)['status'] == 'noSolution'    # a lost answer can be requested again
    time.sleep(2.1)
    app.state.jobs.cleanup()
    assert client('results', {'id': id})[0] == 404


# ------------------------------------------------------------------ access

def testKeys(client):
    assert client('info')[1]['solvers'] == ['HIGHS', 'SCIP']
    for key in (None, 'wrong', 'key-old'):
        code, r = client('info', key=key)
        assert code == 401 and r['status'] == 'error'
    body = {'model': 'm.cmpl', 'files': {'m.cmpl': INFEASIBLE}}
    assert client('solve', body, 'key-daily')[0] == 200
    assert client('solve', body, 'key-daily')[0] == 429


@pytest.mark.parametrize('body, code', [
    ({}, 422), ({'model': 'm.cmpl', 'files': {}}, 422), ({'model': 'm.cmpl', 'files': {'m.cmpl': ''}, 'x': 1}, 422)])
def testInvalid(client, body, code):
    status, r = client('solve', body)
    assert status == code and r['status'] == 'error' and r['message']


def testInvalidJson(client):
    assert client('solve', raw=b'{')[0] == 422
    assert client('nothing', {})[0] == 404
    assert client('solve', {'model': 'm.cmpl', 'files': {'m.cmpl': '#' * 3000000}})[0] == 413


@pytest.mark.parametrize('options, text', [
    (['-modules', 'x'], ''), (['-m', '/tmp/x.mps'], ''), (['-m', '../x.mps'], ''), (['x.cmpl'], ''),
    (['-solver', 'gurobi'], ''), (['-filealias', 'a=b'], ''), (['-xlsdata', 'a.xdat'], ''),
    (['-m=../x.mps'], ''), ([], '%m=/tmp/x'), ([], '%arg -p proto.txt'), ([], ' %arg -m ../x.mps'), ([], '%modules check-only'), ([], '%xlsdata a.xdat'),
    ([], '/* */ \n%arg -solver "gurobi"'), ([], '%arg -no-solution -readfile x')])
def testForbiddenOptions(options, text):
    with pytest.raises(RequestException):
        Problem('m.cmpl', {'m.cmpl': text}, options, False, ['HIGHS', 'SCIP'])


@pytest.mark.parametrize('name', ['', '-x', 'a=b', 'a\nb', '_results/messages.xml', 'a/', 'x' * 300])
def testFileNames(name):
    with pytest.raises(RequestException):
        Problem('m.cmpl', {'m.cmpl': '', name: ''}, [], False, ['HIGHS'])


def testSolverOfCommandLine():
    """ -solver goes before %solver, therefore a solver in the model that the server does not have is no error then """
    def problem(options, model='%arg -solver gurobi', **files):
        return Problem('m.cmpl', {'m.cmpl': model, **files}, options, False, ['HIGHS', 'SCIP'])
    problem(['-solver', 'scip'])
    problem(['-solver=scip'], '%solver gurobi')
    given, header = ('solver;"";%d;"";"";0;0;0;0;1;"%s";""\n' % o for o in ((1, 'scip'), (2, 'gurobi')))
    problem(['-i-opt', 'o'], '', o=given + header)
    for options, files in ((['-solver', 'cplex'], {}), (['-solver-threads', '1'], {}), (['-i-opt', 'o'], {'o': header})):
        with pytest.raises(RequestException):
            problem(options, **files)


def testAllowedOptions():
    Problem('m.cmpl', {'m.cmpl': '%display=nonZeros\n%no-ordered\n%data\n%data: N set\n%opt cplex x=-1\n%arg -m a/x.mps'},
            ['-int-relax', '-solver=scip', '-big-M', '-5', '-strict-dist', '0.01'], False, ['HIGHS', 'SCIP'])


def testHeaderLines():
    text = '%arg -m "a b.mps" # c\n/* \n%arg -p\n*/\n  %data x.cdat : c[P]\nx "/*" y\n%opt highs a=1 // z\n// /*\n%display x'
    assert [(n, w) for n, w in headerLines(text)] == [
        (1, ['arg', '-m', 'a b.mps']), (5, ['data', 'x.cdat', ':', 'c[P]']), (7, ['opt', 'highs', 'a=1']),
        (9, ['display', 'x'])]


# ------------------------------------------------------------------ protection of the server

@pytest.mark.skipif(SANDBOX == 'none', reason='without sandbox')
def testSandbox(client, conf):
    # a file of the server, by its full path
    r = client.run(f"%include {conf['logPath']}/secret.txt\n{INFEASIBLE}")
    assert r['reason'] == 'cmpl' and 'secret.txt' in r['message']
    assert client.run(f'%include /etc/passwd\n{INFEASIBLE}')['reason'] == 'cmpl'
    # HiGHS writes a log file wherever it is told to
    path = os.path.join(conf['logPath'], 'written.log')
    client.run(f'%opt highs log_file={path}\n{MODEL}', {'d.cdat': DATA})
    assert not os.path.exists(path)
    client.run(f'%opt highs log_file=/cmpl/bin/written.log\n{MODEL}', {'d.cdat': DATA})
    assert not os.path.exists(os.path.join(conf['cmplHome'], 'bin', 'written.log'))


def testReadText(tmp_path):
    os.mkfifo(tmp_path / 'pipe')
    (tmp_path / 'text').write_text('x')
    (tmp_path / 'link').symlink_to(tmp_path / 'text')
    assert createdFiles(str(tmp_path), set()) == {'text': 'x'}      # without waiting for a writer


def testOutputLimit(client):
    r = client.run('parameters: { i in 1..60000: echo("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa " + i); }\n' + INFEASIBLE)
    assert r['status'] == 'noSolution' and 1000000 < len(r['output']) < 1100000


# ------------------------------------------------------------------ problems of cmpl -url

def optLine(name, *args, type=1):
    return ';'.join([name, '', str(type), '3', '', '0', '0', '0', '0', str(len(args)),
                     *(f'"{a}";4' for a in args)]) + '\n'


@pytest.mark.parametrize('line', [optLine('modules', 'x'), optLine('m', '../x.mps'), optLine('m', 'a\\"b/../x'),
                                  optLine('solver', 'gurobi', type=2), 'solver;;3', 'x'])
def testForbiddenOptFile(line):
    with pytest.raises(RequestException):
        Problem('m.cmpl', {'m.cmpl': '', 'm.opt': line}, ['-i-opt', 'm.opt'], False, ['HIGHS'])


def testOptFile():
    text = optLine('solver', 'highs') + optLine('opt', 'highs', 'a;"b', type=2).replace('a;"b', r'a;\"b') + optLine('m')
    # the names of data files say nothing about their content
    files = {'m.cmpl': '', 'm.opt': text, 'm.ext': '', 'data.txt': '%P set < 1 2 >'}
    Problem('m.cmpl', files, ['-i-opt', 'm.opt', '-i-extern', 'm.ext'], False, ['HIGHS'])
    for options in (['-i-opt'], ['-i-opt', 'x.opt'], ['-i-extern', '/etc/passwd'], ['-no-i-opt', 'm.opt']):
        with pytest.raises(RequestException):
            Problem('m.cmpl', files, options, False, ['HIGHS'])


# ------------------------------------------------------------------ versions of the clients

def testVersionText():
    assert splitBuild('3.0.0 (6ef5ea8+)') == ('3.0.0', '6ef5ea8+')
    assert splitBuild('3.0.0') == ('3.0.0', '')


def testMinClientVersions(client, monkeypatch):
    info = client('info')[1]
    assert info['minClientVersions'] == MIN_CLIENT_VERSIONS and 'cmplBuild' in info and ' ' not in info['cmpl']
    monkeypatch.setitem(MIN_CLIENT_VERSIONS, 'cmpl', '3.1.0')
    for ok in 'cmpl/3.1.0', 'cmpl/3.1', 'cmpl/3.10.0 (6ef5ea8)', 'cmpl/4.0.0', 'cmpl/x', 'cmpl', 'cmplStudio/1.0.0', 'other/0.1':
        checkClient(ok)
    # a client without the header is one of the first versions
    for old in 'cmpl/3.0.9 (6ef5ea8)', 'cmpl/2.9', None:
        with pytest.raises(RequestException):
            checkClient(old)
    body = {'model': 'm.cmpl', 'files': {'m.cmpl': INFEASIBLE}}
    code, r = client('solve', body, headers={'X-CMPL-Client': 'cmpl/3.0.0 (6ef5ea8)'})
    assert code == 426 and r['reason'] == 'clientVersion'
    assert 'at least CMPL 3.1.0, but this is version 3.0.0' in r['message']
    # the version counts also if the client sends something that is not possible any more, but the key comes first
    assert client('solve', {'old': 1}, headers={'X-CMPL-Client': 'cmpl/3.0.0'})[0] == 426
    assert client('solve', body, key='wrong', headers={'X-CMPL-Client': 'cmpl/3.0.0'})[0] == 401
    code, r = client('solve', body)
    assert code == 426 and 'CMPL 3.1.0 and Cmpl Studio 1.0.0' in r['message']
    # the client can always ask what is needed
    assert client('info')[1]['minClientVersions']['cmpl'] == '3.1.0'


@pytest.mark.parametrize('file', sorted(glob.glob(os.path.join(os.path.dirname(__file__), 'v1', '*.json'))),
                         ids=os.path.basename)
def testOlderRequests(client, file):
    """ Requests recorded from released clients. These files are never changed: within /v1/ the server has to accept
        them and to answer with the same fields, unless MIN_CLIENT_VERSIONS excludes the version. """
    with open(file, encoding='utf-8') as f:
        recorded = json.load(f)
    code, r = client('solve', recorded['body'], headers=recorded['headers'])
    assert code == 200 and isinstance(r['id'], str)
    r = client.wait(r['id'])
    assert r['status'] == 'solution' and isinstance(r['message'], str) and r['runTime'] >= 0
    assert r['outputOffset'] == len(r['output']) > 0
    if recorded['body'].get('resultFormat') == 'json':
        assert r['messages']['format'] == 'CmplMessages' and r['messages']['status'] == 'ok'
        assert r['solution']['format'] == 'CmplSolution' and r['solution']['solutions'][0]['objectiveValue'] == 77.5
    else:
        assert '<CmplMessages' in r['messages'] and '<generalStatus>normal<' in r['messages']
        assert '<CmplSolutions' in r['solution'] and 'value="77.5"' in r['solution']
    assert sorted(r.get('files', {})) == recorded['files']
    info = client('info')[1]
    assert {'server', 'cmpl', 'solvers', 'key', 'limits'} <= set(info)
    code, r = client('cancel', {'id': client.solve(HARD)})
    assert code == 200 and {'id', 'status', 'message'} <= set(r)


# the cmpl of the server and those of CMPL_TEST_CLIENTS
CLIENTS = [None, *filter(None, os.environ.get('CMPL_TEST_CLIENTS', '').split(os.pathsep))]


@pytest.fixture(params=CLIENTS, ids=lambda c: c or 'same')
def cmpl(request, client, conf, tmp_path):
    home = request.param or conf['cmplHome']
    exe = os.path.join(home, 'bin', 'cmpl')
    if '-onServer' not in subprocess.run([exe, '-h'], capture_output=True, text=True).stdout:
        pytest.skip('this cmpl does not know -onServer')
    env = {**os.environ, 'CMPLHOME': os.path.join(home, ''), 'HOME': str(tmp_path / 'home')}
    env.pop('CMPL_API_KEY', None)
    (tmp_path / 'home').mkdir()
    url = client.url[:-len('/v1/')]

    def run(*args, key='key-a', input='', start=False, server=('-url', url)):
        e = {**env, 'CMPL_API_KEY': key} if key else env
        if start:
            return subprocess.Popen([exe, *args, *server], cwd=tmp_path, env=e, text=True, stdout=subprocess.PIPE)
        return subprocess.run([exe, *args, *server], cwd=tmp_path, env=e, input=input, text=True,
                              capture_output=True, timeout=60)
    run.otherVersion = request.param is not None
    with open(exe, 'rb') as f:
        binary = f.read()
    run.knowsVersions, run.knowsJson = b'X-CMPL-Client' in binary, b'resultFormats' in binary
    return run


def testCmplUrl(cmpl, tmp_path):
    (tmp_path / 'sub').mkdir()
    (tmp_path / 'sub/m.cmpl').write_text('%arg -solver scip\n%include con.cmpl\n' + MODEL)
    (tmp_path / 'sub/con.cmpl').write_text('parameters: third := 1/3;\n')
    (tmp_path / 'sub/d.cdat').write_text(DATA)
    r = cmpl('sub/m.cmpl', '-solution', 's', '-cmsg', 'c', '-display', 'nonZeros', '-fm', 'out.mps')
    assert not r.stderr and (tmp_path / 'out.mps').read_text().count('\nNAME m\n') == 1
    r = cmpl('sub/m.cmpl', '-solution', 's', '-cmsg', 'c', '-display', 'nonZeros')
    solution = (tmp_path / 's').read_text()
    assert 'SCIP' in solution and 'x[B]' in solution and 'x[A]' not in solution
    if cmpl.knowsJson:
        assert json.loads(solution)['solutions'][0]['objectiveValue'] == 20
        assert json.loads((tmp_path / 'c').read_text())['status'] == 'ok'
        # the same documents as without server, apart from what the server uses itself
        for n in 's', 'c':
            (tmp_path / n).rename(tmp_path / (n + '1'))
        cmpl('sub/m.cmpl', '-solution', 's', '-cmsg', 'c', '-display', 'nonZeros', server=())
        for n in 's', 'c':
            assert (tmp_path / n).read_text() == (tmp_path / (n + '1')).read_text()
    else:
        assert 'value="20"' in solution and '<generalStatus>normal<' in (tmp_path / 'c').read_text()
    # -solver goes before %solver, also if the server does not have the solver in the model
    (tmp_path / 'g.cmpl').write_text('%arg -solver gurobi\n' + MODEL)
    (tmp_path / 'd.cdat').write_text(DATA)
    r = cmpl('g.cmpl', '-solver', 'highs', '-solution', 'g')
    assert 'HIGHS' in (tmp_path / 'g').read_text(), r.stderr


def testCmplUrlErrors(cmpl, tmp_path):
    (tmp_path / 'm.cmpl').write_text('variables: x: real[0..5];\nobjectives: y->max;\n')
    r = cmpl('m.cmpl', '-cmsg', 'c')
    assert r.stdout.count("symbol 'y' is not defined; at m.cmpl:2.") == 1
    messages = (tmp_path / 'c').read_text()
    if cmpl.knowsJson:
        m = json.loads(messages)['messages'][0]
        assert m['text'] == "symbol 'y' is not defined" and m['location']['file'] == 'm.cmpl' and m['location']['line'] == 2
        # also after a fatal error
        (tmp_path / 'f.cmpl').write_text('%data missing.cdat\n' + INFEASIBLE)
        assert cmpl('f.cmpl', '-cmsg', 'c').returncode == 100
        assert json.loads((tmp_path / 'c').read_text())['messages'][0]['type'] == 'fatal'
    else:
        assert "symbol &apos;y&apos; is not defined" in messages
    assert 'API key is invalid' in cmpl('m.cmpl', key='wrong').stderr
    assert 'API key is missing' in cmpl('m.cmpl', key=None).stderr


def testCmplSaveKey(cmpl, tmp_path):
    if cmpl.otherVersion:
        pytest.skip('files of the user, not the interface')
    (tmp_path / 'm.cmpl').write_text(INFEASIBLE)
    assert cmpl('-save-key', key=None, input='wrong\n').returncode == 1
    assert cmpl('-save-key', key=None, input='key-a\n').returncode == 0
    assert os.stat(tmp_path / 'home/.cmpl3/servers').st_mode & 0o777 == 0o600
    assert 'No solution has been found' in cmpl('m.cmpl', key=None).stdout
    assert cmpl('-save-key', key=None, input='\n').returncode == 0
    assert (tmp_path / 'home/.cmpl3/servers').read_text() == ''


def testCmplOnServer(cmpl, client, tmp_path):
    if cmpl.otherVersion:
        pytest.skip('files of the user, not the interface')
    (tmp_path / 'm.cmpl').write_text(INFEASIBLE)
    servers = tmp_path / 'home/.cmpl3/servers'
    other = 'http://127.0.0.1:1'                # nobody answers there
    solved = 'No solution has been found'

    def onServer(*args, model='m.cmpl', **kw):
        return cmpl(model, *args, server=('-onServer',), **kw)
    assert 'there is no default CMPL server' in onServer().stderr

    # the first stored server becomes the default server, a second one does not change it
    assert 'Default server' in cmpl('-save-key', key=None, input='key-a\n').stdout
    assert 'Default server' not in cmpl('-save-key', key=None, input='x\n', server=('-url', other)).stdout
    r = onServer(key=None)
    assert solved in r.stdout and client.url[:-4] in r.stdout and not r.stderr
    assert solved in onServer().stdout
    assert 'invalid' in onServer(key='wrong').stderr

    # -url goes before -onServer, its key is that of the same address
    r = onServer('-url', other, key=None)
    assert other in r.stdout and solved not in r.stdout and 'CMPL server: ' in r.stderr
    assert solved in cmpl('m.cmpl', '-onServer', key=None).stdout

    # an address in the header of the model is an error, there the command line goes before the header
    (tmp_path / 'u.cmpl').write_text(f'%arg -url {other}\n' + INFEASIBLE)
    (tmp_path / 'o.cmpl').write_text('%arg -onServer\n' + INFEASIBLE)
    for r in onServer(model='u.cmpl'), cmpl('u.cmpl', server=()):
        assert 'CMPL server' not in r.stdout and '-url is not allowed in the cmpl header' in r.stderr
    assert client.url[:-4] in cmpl('o.cmpl', server=()).stdout
    assert other in cmpl('o.cmpl', server=('-url', other)).stdout
    for args in ('m.cmpl', '-no-url'), ('o.cmpl', '-no-onServer'), ('o.cmpl', '-no-url'):
        r = cmpl(*args, server=())
        assert 'CMPL server' not in r.stdout and solved in r.stdout

    # another default server, renewing and deleting its key
    assert other in cmpl('-default-server', server=('-url', other)).stdout
    assert other in cmpl('-default-server', server=()).stdout
    assert cmpl('-default-server').returncode == 0
    assert cmpl('-save-key', server=(), input='key-b\n').returncode == 0
    assert servers.read_text().count(client.url[:-4]) == 2 and 'key-a' not in servers.read_text()
    assert cmpl('-save-key', server=(), input='\n').returncode == 0
    assert servers.read_text() == other + ' x\n'
    assert cmpl('-default-server', server=()).returncode == 1


def testCmplVersions(cmpl, app, tmp_path, monkeypatch):
    if not cmpl.knowsVersions:
        pytest.skip('this cmpl does not know the versions')
    (tmp_path / 'm.cmpl').write_text('variables: x: real[0..5];\nobjectives: y->max;\n')
    (tmp_path / 'ok.cmpl').write_text(INFEASIBLE)
    jobs = app.state.jobs
    note = 'This can be the cause of the error'

    # another commit or an older version: only an error tells it
    monkeypatch.setattr(jobs, 'cmplBuild', 'other')
    r = cmpl('m.cmpl', '-cmsg', 'c.xml')
    assert r.stderr.count(note) == 1 and 'the server has CMPL 3.0.0 (other), but this is CMPL 3.0.0' in r.stderr
    assert note in (tmp_path / 'c.xml').read_text() and "symbol 'y' is not defined" in r.stdout
    assert note not in cmpl('ok.cmpl').stderr
    monkeypatch.setattr(jobs, 'cmplVersion', '3.5.0')
    assert note not in cmpl('m.cmpl').stderr

    # not allowed
    monkeypatch.setattr(jobs, 'cmplVersion', '2.9.0')
    r = cmpl('ok.cmpl')
    assert 'this server has CMPL 2.9.0 (other), but at least CMPL 3.0.0 is needed' in r.stderr
    assert 'No solution' not in r.stdout
    monkeypatch.setattr(jobs, 'cmplVersion', '3.5.0')
    monkeypatch.setitem(MIN_CLIENT_VERSIONS, 'cmpl', '3.5.0')
    r = cmpl('ok.cmpl')
    assert 'this server needs at least CMPL 3.5.0, but this is CMPL 3.0.0' in r.stderr and 'No solution' not in r.stdout


def testCmplUrlCancel(cmpl, tmp_path):
    (tmp_path / 'm.cmpl').write_text(HARD)
    p = cmpl('m.cmpl', start=True)
    end = time.time() + 20
    while not solvers() and time.time() < end:
        time.sleep(0.1)
    assert solvers()
    p.terminate()
    out = p.communicate(timeout=5)[0]
    assert p.returncode == -15 and 'has been cancelled' in out
    end = time.time() + 5
    while solvers() and time.time() < end:
        time.sleep(0.1)
    assert not solvers()

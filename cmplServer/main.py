""" REST interface of the CMPL server - see docs/api.md

    uvicorn cmplServer.main:app --host 127.0.0.1 --port 8008        exactly one worker: the queue is in its memory """

import asyncio
import contextlib
import logging
import logging.handlers
import os
import time
from typing import Literal

from fastapi import Depends, FastAPI, Header, Request, Security
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from . import API_VERSION, __version__
from .apiKeys import ApiKey, ApiKeyStore, RequestCounter
from .config import loadConfig
from .errors import RequestException
from .jobs import MB, JobManager
from .problem import Problem
from .versions import MIN_CLIENT_VERSIONS, checkClient


def createLogger(conf):
    logger = logging.getLogger('cmplServer')
    logger.setLevel(logging.DEBUG if conf['debugging'] else logging.INFO)
    if not logger.handlers:
        os.makedirs(conf['logPath'], exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            os.path.join(conf['logPath'], 'cmplServer.log'), maxBytes=conf['logMaxBytes'],
            backupCount=conf['logBackupCount'], encoding='utf-8')
        handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
        logger.addHandler(handler)
    return logger


class RequestSizeLimit:
    """ rejects bodies larger than maxRequestSize without keeping them in memory """

    def __init__(self, app, limit):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        body, size, more = [], 0, scope['method'] in ('POST', 'PUT', 'PATCH')
        # a body too large is still received (without keeping it) up to a point, else the client gets no answer but
        # a broken connection
        while more and size <= 10 * self.limit:
            message = await receive()
            if message['type'] == 'http.disconnect':
                return
            data, more = message.get('body', b''), message.get('more_body', False)
            size += len(data)
            body = [*body, data] if size <= self.limit else []
        if size > self.limit:
            return await failure(f'the request is larger than {self.limit // MB} MB', 413)(scope, receive, send)
        data, sent = b''.join(body), False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {'type': 'http.request', 'body': data, 'more_body': False}

        await self.app(scope, replay, send)


def failure(message, httpStatus, reason=None):
    return JSONResponse({'status': 'error', 'message': message, **({'reason': reason} if reason else {})},
                        status_code=httpStatus)


class SolveItem(BaseModel):
    model_config = ConfigDict(extra='forbid')
    model: str
    files: dict[str, str]
    options: list[str] = []
    mode: Literal['solve', 'check'] = 'solve'
    maxRunTime: int | None = Field(default=None, ge=1)
    resultFormat: Literal['xml', 'json'] = 'xml'


class ResultItem(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str
    outputOffset: int | None = Field(default=None, ge=0)
    wait: float = Field(default=0, ge=0, le=20)


class CancelItem(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str


def createApp(conf=None):
    conf = conf or loadConfig()
    logger = createLogger(conf)
    jobs = JobManager(conf, logger)
    keys = ApiKeyStore(conf, logger) if conf['authentication'] else None
    counter = RequestCounter()
    anonymous = ApiKey({'name': 'anonymous', 'hash': '-'}, conf)
    if keys is None:
        logger.warning('authentication is disabled - the server is open for everyone')
    if conf['sandbox'] == 'none':
        logger.warning('sandbox is disabled - models can read and write files of the server')
    logger.info('server %s with CMPL %s started - solvers %s - %d x %d cores', __version__,
                f'{jobs.cmplVersion} ({jobs.cmplBuild})' if jobs.cmplBuild else jobs.cmplVersion,
                ', '.join(conf['solvers']), conf['maxProblems'], conf['solverThreads'])

    docs = {} if conf['docs'] else {'docs_url': None, 'redoc_url': None, 'openapi_url': None}

    @contextlib.asynccontextmanager
    async def lifespan(app):
        yield
        jobs.shutdown()                 # not only atexit: uvicorn ends by the signal it has received

    app = FastAPI(title='CMPL server', version=__version__, lifespan=lifespan, **docs)
    app.state.jobs = jobs
    app.add_middleware(GZipMiddleware, minimum_size=2000)
    app.add_middleware(RequestSizeLimit, limit=int(conf['maxRequestSize'] * MB))
    if conf['corsOrigins']:
        app.add_middleware(CORSMiddleware, allow_origins=conf['corsOrigins'], allow_methods=['GET', 'POST'],
                           allow_headers=['Content-Type', 'X-API-Key', 'X-CMPL-Client'])

    # errors of a request always have the form {status, message}
    @app.exception_handler(RequestException)
    async def rejected(request: Request, e: RequestException):
        logger.warning('%s rejected - %d - %s', request.url.path, e.httpStatus, e)
        return failure(str(e), e.httpStatus, e.reason)

    @app.exception_handler(HTTPException)
    async def httpError(request: Request, e: HTTPException):
        return failure(str(e.detail), e.status_code)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, e: RequestValidationError):
        text = '; '.join(f"{'.'.join(str(l) for l in x['loc'][1:]) or 'body'}: {x['msg']}" for x in e.errors())
        logger.warning('%s invalid - %s', request.url.path, text)
        return failure(f'invalid request - {text}', 422)

    def authenticate(key: str | None = Security(APIKeyHeader(name='X-API-Key', auto_error=False))):
        if keys is None:
            return anonymous
        if not key:
            raise RequestException('the API key is missing (header X-API-Key)', 401)
        apiKey = keys.lookup(key)
        if apiKey is None:
            raise RequestException('the API key is invalid', 401)
        if not apiKey.isValid():
            raise RequestException(f'the API key {apiKey.name} is expired or disabled', 401)
        return apiKey

    # a dependency, so that it comes before the checks of the body: an old client may send other fields
    def checkVersion(client: str | None = Header(default=None, alias='X-CMPL-Client')):
        checkClient(client)
        return client

    @app.get(f'/{API_VERSION}/info')
    def info(apiKey: ApiKey = Depends(authenticate)):
        return {'server': __version__, 'cmpl': jobs.cmplVersion, 'cmplBuild': jobs.cmplBuild,
                'minClientVersions': MIN_CLIENT_VERSIONS, 'solvers': conf['solvers'],
                'resultFormats': ['xml', 'json'], 'key': apiKey.name,
                'limits': {'maxRunTime': apiKey.maxRunTime, 'maxOpenProblems': apiKey.maxOpenProblems,
                           'maxRequestSize': conf['maxRequestSize'], 'maxPollingPause': conf['maxPollingPause'],
                           'solverThreads': conf['solverThreads']}}

    @app.post(f'/{API_VERSION}/solve')
    def solve(item: SolveItem, apiKey: ApiKey = Depends(authenticate),
              client: str | None = Depends(checkVersion)):
        problem = Problem(item.model, item.files, item.options, item.mode == 'check', conf['solvers'],
                          item.resultFormat == 'json')
        counter.count(apiKey)
        job = jobs.submit(problem, apiKey, item.maxRunTime)
        logger.info('problem %s - key %s - received - %d files - client %.60r', job.id, apiKey.name, len(item.files), client)
        return job.toDict()

    @app.post(f'/{API_VERSION}/results')
    async def results(item: ResultItem, apiKey: ApiKey = Depends(authenticate)):
        job = jobs.get(item.id, apiKey.name)
        # waits until the problem has ended or there is new output, so that clients need few requests
        end = time.time() + item.wait
        while jobs.isOpen(job) and time.time() < end \
                and (item.outputOffset is None or len(job.output) <= item.outputOffset):
            await asyncio.sleep(0.05)
        job.lastAccess = time.time()
        content = job.toDict(item.outputOffset)
        if content['status'] not in ('waiting', 'running') and not job.fetched:
            job.fetched = time.time()
        return JSONResponse(content)

    @app.post(f'/{API_VERSION}/cancel')
    def cancel(item: CancelItem, apiKey: ApiKey = Depends(authenticate)):
        job = jobs.get(item.id, apiKey.name)
        jobs.cancel(job)
        return {'id': job.id, 'status': job.status, 'message': job.message}

    return app


def __getattr__(name):
    # the app is created when uvicorn asks for it, so that the tests can import this module
    if name == 'app':
        app = globals()['app'] = createApp()
        return app
    raise AttributeError(name)

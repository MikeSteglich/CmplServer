""" API keys - as in the LogisticsLab server: only the sha256 hash of a key is stored, the key file is reloaded
    automatically when it has been changed """

import datetime
import hashlib
import os
import secrets
import threading

import yaml

from .errors import RequestException, ServerException


def hashKey(key):
    # keys are random, so a fast hash is sufficient
    return hashlib.sha256(key.encode('utf-8')).hexdigest()


def newKey():
    return secrets.token_urlsafe(32)


class ApiKey:
    """ name             identifies the key in the logs and owns the problems submitted with it
        hash             sha256 hash of the key
        expires          optional, last valid day
        maxOpenProblems  optional, waiting or running problems
        maxRequestsPerDay optional, submitted problems per day, default: no limit
        maxRunTime       optional, seconds per problem
        disabled         optional, True blocks the key """

    FIELDS = {'name', 'hash', 'expires', 'maxOpenProblems', 'maxRequestsPerDay', 'maxRunTime', 'disabled'}

    def __init__(self, entry, conf):
        if not isinstance(entry, dict) or not entry.get('name') or not entry.get('hash'):
            raise ServerException('api key entry without name or hash')
        self.name = str(entry['name'])
        if set(entry) - self.FIELDS:
            raise ServerException(f'api key {self.name}: unknown fields {", ".join(sorted(set(entry) - self.FIELDS))}')
        self.hash = str(entry['hash'])
        expires = entry.get('expires')
        self.expires = datetime.date.fromisoformat(expires) if isinstance(expires, str) else expires
        self.maxOpenProblems = self.__positive(entry, 'maxOpenProblems', conf['maxOpenProblemsPerKey'])
        self.maxRequestsPerDay = self.__positive(entry, 'maxRequestsPerDay', None)
        self.maxRunTime = self.__positive(entry, 'maxRunTime', conf['maxRunTime'])
        self.disabled = bool(entry.get('disabled', False))

    def __positive(self, entry, field, default):
        value = entry.get(field)
        if value is None:
            return default
        if int(value) < 1:
            raise ServerException(f'api key {self.name}: wrong {field}')
        return int(value)

    def isValid(self):
        return not self.disabled and not (self.expires and datetime.date.today() > self.expires)


class ApiKeyStore:
    def __init__(self, conf, logger):
        self.__file = conf['apiKeyFile']
        self.__conf = conf
        self.__logger = logger
        self.__keys = {}
        self.__stamp = None
        self.__lock = threading.Lock()
        if not os.path.isfile(self.__file):
            raise ServerException(f'api key file {self.__file} does not exist - create a key: '
                                  f'python -m cmplServer.manageKeys add NAME')
        self.__reload()

    def __reload(self):
        s = os.stat(self.__file)
        stamp = (s.st_mtime_ns, s.st_ino)
        if stamp == self.__stamp:
            return
        self.__stamp = stamp        # a broken file is reported once and not with every request
        with open(self.__file, encoding='utf-8') as f:
            keys = [ApiKey(e, self.__conf) for e in yaml.safe_load(f) or []]
        self.__keys = {k.hash: k for k in keys}
        self.__logger.info('%d api keys loaded', len(keys))

    def lookup(self, key):
        with self.__lock:
            try:
                self.__reload()
            except Exception as e:
                # a broken key file must not stop the server - the last valid keys are used
                self.__logger.error('cannot reload the api key file - %s', e)
            return self.__keys.get(hashKey(key))


class RequestCounter:
    """ submitted problems per key and day - in memory, a restart of the server sets the counters back """

    def __init__(self):
        self.__day = None
        self.__counts = {}
        self.__lock = threading.Lock()

    def count(self, apiKey):
        if apiKey.maxRequestsPerDay is None:
            return
        with self.__lock:
            today = datetime.date.today()
            if today != self.__day:
                self.__day, self.__counts = today, {}
            n = self.__counts.get(apiKey.name, 0)
            if n >= apiKey.maxRequestsPerDay:
                raise RequestException(f'the limit of {apiKey.maxRequestsPerDay} problems per day has been reached', 429)
            self.__counts[apiKey.name] = n + 1

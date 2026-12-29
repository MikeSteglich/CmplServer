""" Versions of the clients and of cmpl """

import re

from .errors import RequestException

# Oldest versions of the clients that the server works with. They depend on this code and not on the machine, therefore
# they are no setting. To raise only if the server can no longer handle what older versions send or if these cannot
# handle its answers, not for each new version.
MIN_CLIENT_VERSIONS = {'cmpl': '3.0.0', 'cmplStudio': '1.0.0'}

# Clients of these first versions do not yet send the header X-CMPL-Client.
FIRST_CLIENT_VERSIONS = {'cmpl': '3.0.0', 'cmplStudio': '1.0.0'}

NAMES = {'cmpl': 'CMPL', 'cmplStudio': 'Cmpl Studio'}


def parse(version):
    """ '3.1.0' -> (3, 1, 0), None if it is no version number """
    m = re.match(r'(\d{1,6})(?:\.(\d{1,6}))?(?:\.(\d{1,6}))?(?![\d])', version or '')
    return tuple(int(x or 0) for x in m.groups()) if m else None


def splitBuild(text):
    """ '3.0.0 (6ef5ea8)' as cmpl -v writes it -> ('3.0.0', '6ef5ea8') """
    m = re.fullmatch(r'(\S+)(?: \((.*)\))?', text)
    return (m[1], m[2] or '') if m else (text, '')


def checkClient(header):
    """ rejects a client that is too old - header: X-CMPL-Client, e.g. 'cmpl/3.0.0 (6ef5ea8)', None: not sent """
    if not header:
        # its program is not known, so it has to be recent enough for all of them
        for name, version in FIRST_CLIENT_VERSIONS.items():
            if parse(version) < parse(MIN_CLIENT_VERSIONS[name]):
                raise tooOld(' and '.join(f'{NAMES[n]} {v}' for n, v in MIN_CLIENT_VERSIONS.items()))
        return
    name, _, version = header.partition('/')
    needed, own = MIN_CLIENT_VERSIONS.get(name), parse(version)
    if needed and own and own < parse(needed):
        raise tooOld(f'{NAMES[name]} {needed}', f', but this is version {".".join(map(str, own))}')


def tooOld(needed, own=''):
    return RequestException(f'this server needs at least {needed}{own}. Please update the program.', 426, 'clientVersion')

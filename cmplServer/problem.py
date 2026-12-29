""" A submitted problem: checks of the file names and options, the files of the problem in its working directory """

import os
import re

from .errors import RequestException

# Options of cmpl that a client may use, on the command line (options) and in the header of a model (%arg, %opt, ...).
# Reading and writing by options is limited to the names of result files; everything else, e.g. -modules, -config,
# -readfile or -p, stays with the server. This list gives clear messages - the protection is the sandbox.
OPTIONS = {
    'solver', 'opt', 'solver-threads', 'display', 'obj', 'int-relax', 'threads', 'ordered', 'remodel', 'big-M',
    'strict-dist',
    'int-out-of-range', 'echoduration', 'name-prefix-separator', 'name-prefix-after', 'nameprefix', 'namesep',
    'allow-new-public', 'allow-new-const', 'compat-linenamepref', 'compat-cbsymbols', 'compat-cbh-assign',
    'warn-insert-eos', 'warn-unused', 'mark-used', 'assert-array-sub', 'read-all',
    'del-bound-row', 'del-unnamed-bound-row', 'del-const-row', 'false-as-error', 'name-cond-var', 'name-cond-con',
    'native-sos', 'native-sos2', 'warn-invalid-sos', 'sos-type-only', 'var-prod-linear', 'real-prod-warning',
    'var-prod-decomp', 'bigM-bound', 'add-con-uv', 'silent', 'silent-start',
    # exports and reports: relative file name, the files are part of the results
    'm', 'fm', 'nl', 'nl-names', 'nl-format', 'matrix', 'f%', 'mps-format', 'mps-format-header', 'mps-format-sos',
    'mps-format-qp', 'solutionCsv', 'solutionAscii', 'solutionStdOut', 'solStdOut', 'solution-digits',
}
# only in the header of a model
HEADER = {'data', 'include', 'arg', 'solution', 'solution-xml', 'cmsg', 'cmsg-xml'}
# only in the options of a request: problems that cmpl has precompiled itself (cmpl -url)
PRECOMPILED = {'i-extern', 'i-opt'}
FILE_OPTIONS = {'m', 'fm', 'nl', 'matrix', 'solutionCsv', 'solutionAscii'}

MAX_FILES = 200
ALIAS_DIR = '_files'            # files whose names lie outside of the working directory
RESULT_DIR = '_results'         # messages and solution of cmpl
MESSAGES, MESSAGES_XML = f'{RESULT_DIR}/messages.json', f'{RESULT_DIR}/messages.xml'
SOLUTION, SOLUTION_XML = f'{RESULT_DIR}/solution.json', f'{RESULT_DIR}/solution.xml'
RESERVED = {ALIAS_DIR, RESULT_DIR, '_tmp'}


def isLocalName(name):
    """ a relative name within the working directory """
    parts = name.split('/')
    return '\\' not in name and ':' not in name and not name.startswith('/') and '' not in parts \
        and '.' not in parts and '..' not in parts


def checkName(name):
    if not name or len(name) > 500 or re.search(r'[\x00-\x1f\x7f="]', name) or name.startswith('-') \
            or name.endswith(('/', '\\')):
        raise RequestException(f'wrong file name {name!r}')
    if any(len(p.encode('utf-8')) > 200 for p in name.split('/')):
        raise RequestException(f'file name too long {name!r}')
    if isLocalName(name) and name.split('/')[0] in RESERVED:
        raise RequestException(f'the name {name!r} is reserved by the server')


def splitOption(word):
    """ (name without no-, arguments given with =) of an option without its - """
    name, eq, arg = word.partition('=')
    return name[3:] if name.startswith('no-') else name, [arg] if eq else []


def isOption(word):
    """ -name, but not a negative number as argument """
    return re.match(r'-[A-Za-z*]', word) is not None


def checkOptions(words, where, solvers, header=False):
    """ checks the options of a command line or %arg line """
    allowed = OPTIONS | (HEADER if header else set())
    if words and not isOption(words[0]):
        raise RequestException(f'{where}: {words[0]!r} is not an option')
    for i, word in enumerate(words):
        if isOption(word):
            name, args = splitOption(word[1:])
            checkOption(name, args or [w for w in words[i + 1:i + 2] if not isOption(w)], where, solvers, allowed)


def optFileOptions(text):
    """ (line number, whether from the header, name, arguments) of a file written by cmpl with its options, see
        CmdLineOptList::writeToOptFile:
        name;module;type;location;location;negated;priority;sepArgStart;useCount;number of arguments{;"argument";location}
    """
    for nr, line in enumerate(text.split('\n'), 1):
        if not line.strip() or line[0] in '# \t':
            continue
        fields = re.findall(r'((?:"(?:[^"\\]|\\.)*"|[^;"])*)(?:;|$)', line)
        if len(fields) < 10 or fields[2] not in ('1', '2') or not fields[9].isdigit():
            raise RequestException(f'line {nr} of the file with the options is wrong')
        args = fields[10::2][:int(fields[9])]
        yield nr, fields[2] == '2', fields[0], [re.sub(r'\\(.)', r'\1', a[1:-1]) if a[:1] == '"' else a for a in args]


def checkOption(name, args, where, solvers, allowed):
    """ solvers: names of the solvers that can be chosen, None: the option solver is without effect """
    if name in ('xlsdata', 'xdat'):
        raise RequestException(f'{where}: the server does not read Excel files. The client has to convert XlsData to '
                               f'CmplData and to replace %xlsdata by %data.')
    if name not in allowed:
        raise RequestException(f'{where}: the option {name} is not possible on a CMPL server')
    # options for solvers the server does not have (opt) are without effect
    if name == 'solver' and solvers is not None and args and args[0].upper() not in solvers:
        raise RequestException(f'{where}: the server does not offer the solver {args[0]}, only {", ".join(solvers)}')
    if name in FILE_OPTIONS and args and (not isLocalName(args[0]) or args[0].split('/')[0] in RESERVED):
        raise RequestException(f'{where}: {name} only with a relative file name without ..')


def headerLines(text):
    """ (line number, words) of the header lines of a CMPL file: lines that start with %, not within comments """
    inComment = False
    for nr, line in enumerate(text.split('\n'), 1):
        if not inComment and line.lstrip().startswith('%'):
            words = []
            for m in re.finditer(r'"((?:[^"]|"")*)"|[^\s"]+', line.lstrip()[1:]):
                if m[1] is None and m[0].startswith(('#', '//', '/*')):
                    break
                words.append(m[0] if m[1] is None else m[1].replace('""', '"'))
            if words:
                yield nr, words
            continue
        # strings, line comments and block comments
        pos = 0
        while pos < len(line):
            if inComment:
                end = line.find('*/', pos)
                if end < 0:
                    break
                inComment, pos = False, end + 2
                continue
            m = re.compile(r'"(?:[^"\\]|\\.)*"|#|//|/\*').search(line, pos)
            if not m or m[0] in ('#', '//'):
                break
            inComment, pos = m[0] == '/*', m.end()


def checkHeader(name, text, solvers):
    for nr, words in headerLines(text):
        where = f'{name}:{nr}'
        first = words[0].split(':')[0]
        if first == 'arg':
            checkOptions(words[1:], where, solvers, header=True)
        else:
            option, args = splitOption(first)
            checkOption(option, args or words[1:2], where, solvers, OPTIONS | HEADER)


class Problem:
    """ request of /v1/solve """

    def __init__(self, model, files, options, check, solvers, json=False):
        for name in files:
            checkName(name)
        if len(files) > MAX_FILES:
            raise RequestException(f'too many files - maximum is {MAX_FILES}')
        if model not in files:
            raise RequestException(f'the text of the model {model!r} is missing in files')
        if not isLocalName(model):
            raise RequestException(f'the name of the model {model!r} has to be a relative name without ..')
        own = self.precompiledFiles(options, files)
        words = [o for i, o in enumerate(options) if i not in own]
        checkOptions(words, 'options', solvers)
        optFile = [o for i, option in own.items() if option == 'i-opt' for o in optFileOptions(files[options[i]])]
        # -solver goes before %solver, so that the solver in the model doesn't matter then
        given = any(re.match(r'-solver(=|$)', w) for w in words) \
            or any(name == 'solver' and args and not header for _, header, name, args in optFile)
        headerSolvers = None if given else solvers
        if own:
            # includes are already part of the model, all others are data files
            checkHeader(model, files[model], headerSolvers)
            for _, header, name, args in optFile:
                checkOption(name, args, f'option {name}', headerSolvers if header else solvers, OPTIONS)
        else:
            for name, text in files.items():
                if not name.lower().endswith('.cdat'):
                    checkHeader(name, text, headerSolvers)
        self.model = model
        self.files = files
        self.options = options
        self.check = check
        self.json = json                # messages and solution as JSON, otherwise in the XML format of the first version
        # name in the model -> name in the working directory
        self.aliases = {n: f'{ALIAS_DIR}/{i}{os.path.splitext(n)[1]}'
                        for i, n in enumerate(files) if not isLocalName(n)}

    @staticmethod
    def precompiledFiles(options, files):
        """ indices of the options -i-extern and -i-opt and of their files: index -> None or, for a file, its option """
        own = {}
        for i, option in enumerate(options):
            if option[1:] in PRECOMPILED and option[0] == '-':
                name = options[i + 1] if i + 1 < len(options) else ''
                if name not in files or not isLocalName(name):
                    raise RequestException(f'the file {name!r} of the option {option} has to be one of files')
                own[i], own[i + 1] = None, option[1:]
        return own

    def write(self, directory):
        for sub in RESERVED:
            os.mkdir(os.path.join(directory, sub))
        try:
            for name, text in self.files.items():
                path = os.path.join(directory, self.aliases.get(name, name))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, 'w', encoding='utf-8', newline='') as f:
                    f.write(text)
        except (FileExistsError, IsADirectoryError, NotADirectoryError):
            raise RequestException('a file and a folder have the same name')

    def arguments(self):
        """ arguments of cmpl - those of the server at the end of a command line precede those of a model

            The JSON documents are always written, the server needs them for the status. The XML documents are also
            given if they are not wanted, because the model could contain these options with another name. """
        args = [self.model, *self.options, '-cmsg', MESSAGES, '-cmsg-xml', MESSAGES_XML]
        if self.check:
            args += ['-modules', 'check-only', '-no-warn-unused']
        else:
            args += ['-solution', SOLUTION, *(['-no-solution-xml'] if self.json else ['-solution-xml', SOLUTION_XML])]
        if self.aliases:
            args += ['-filealias', *(f'{n}={a}' for n, a in self.aliases.items())]
        return args

    def names(self, text):
        """ names as in the model in place of those in the working directory """
        for name, alias in self.aliases.items():
            text = text.replace(alias, name)
        return text

    def namesIn(self, value):
        """ the same for all texts of a JSON value """
        if not self.aliases:
            return value
        if isinstance(value, dict):
            return {k: self.namesIn(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.namesIn(v) for v in value]
        return self.names(value) if isinstance(value, str) else value

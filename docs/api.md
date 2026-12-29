# Interface of the CMPL server, version 1

All calls use JSON (UTF-8) and the header `X-API-Key`. The server knows CMPL and CmplData only. XlsData stays with the client: it converts the Excel data to CmplData, replaces `%xlsdata` by `%data` and writes the solution to the Excel file.

| Call | Purpose |
|---|---|
| `GET /v1/info` | versions, solvers and limits, also to test address and key |
| `POST /v1/solve` | submit a model |
| `POST /v1/results` | status, new output and, at the end, the results |
| `POST /v1/cancel` | stop a waiting or running problem |

## `GET /v1/info`

```json
{"server": "1.0.0", "cmpl": "3.0.0", "cmplBuild": "6ef5ea8",
 "minClientVersions": {"cmpl": "3.0.0", "cmplStudio": "1.0.0"}, "solvers": ["HIGHS", "SCIP"], "resultFormats": ["xml", "json"], "key": "mike",
 "limits": {"maxRunTime": 600, "maxOpenProblems": 3, "maxRequestSize": 20, "maxPollingPause": 120, "solverThreads": 2}}
```

Times are in seconds, `maxRequestSize` in MB. `cmplBuild` is the commit CMPL was built from, empty if it is unknown. Servers before 2026-12-29 send neither `cmplBuild` nor `minClientVersions`. `resultFormats` are the possible values of `resultFormat` in `/v1/solve`; a server without this field knows only `xml` and rejects `resultFormat`.

## Versions of clients and server

Client and server each know the oldest version of the other side they work with. These values are part of the programs, not of the settings, and are raised only when something becomes incompatible.

- **The client sends its version** with every request in the header `X-CMPL-Client`, `<name>/<version>`, optionally with the commit: `cmpl/3.0.0 (6ef5ea8)` or `cmplStudio/1.0.0`. It is a header because servers reject unknown fields. Other programs may use a name of their own or leave the header out.
- **The server rejects clients that are too old** (`minClientVersions`, in `cmplServer/versions.py`): `/v1/solve` answers with 426 and `"reason": "clientVersion"`. `/v1/info` always answers. The first versions of cmpl (3.0.0) and Cmpl Studio (1.0.0) did not send the header, therefore a request without it counts as one of them: it is accepted until one of the values is raised.
- **The client rejects servers that are too old:** it compares `cmpl` of `/v1/info` with its own minimum before it sends a model (`CMPL_MIN_SERVER_VERSION` in cmpl, `minServerCmpl` in Cmpl Studio).
- **An older version that is still allowed** computes. If the model fails there, cmpl and Cmpl Studio add both versions to the error, because an element of the language that the server does not know yet can be the cause.

## Rules for changes

Within `/v1/` there are only additions: new calls, new optional fields of requests, new fields of answers. Existing fields, values and status codes keep their meaning, and clients ignore fields they do not know. A new field of a request is rejected by older servers, so a client may only send it if `cmpl` of `/v1/info` is new enough. Everything else needs `/v2/` beside `/v1/`.

`tests/v1/` contains requests recorded from released clients, and the tests send them to the server. These files are never changed; each release that sends something new adds one. `CMPL_TEST_CLIENTS` also tests complete older versions of cmpl.

## `POST /v1/solve`

```json
{"model": "production.cmpl",
 "files": {"production.cmpl": "%data production.cdat\n...", "production.cdat": "P set < A B >\n..."},
 "options": ["-solver", "scip"],
 "mode": "solve",
 "maxRunTime": 60,
 "resultFormat": "json"}
```

| Field | |
|---|---|
| `model` | name of the model, one of `files`; relative, without `..` |
| `files` | name → text of the model, all files of `%include` and all CmplData files |
| `options` | optional, options of cmpl as on the command line, one word per element |
| `mode` | optional, `solve` (default) or `check` for a syntax check without solving |
| `maxRunTime` | optional, seconds; the limit of the key applies as well |
| `resultFormat` | optional, format of `messages` and `solution` in the results: `json` or `xml` (default, for clients of the first version). Only if `resultFormats` of `/v1/info` contains it |

- **Names of files:** exactly as written in the model, also `../data/a.cdat` or an absolute path. The messages use these names too. An included file that includes a file itself names it relative to its own folder: if `sub/a.cmpl` contains `%include b.cmpl`, the name is `sub/b.cmpl`.
- **Without `%data` file name:** as in cmpl, `%data` means `<model>.cdat`.
- **Options:** everything about solving, modelling, exports and reports is possible, in `options` and in the header of the model. Options that control cmpl itself or read files are rejected with 422, e.g. `-modules`, `-config`, `-filealias`, `-i`, `-p`. `-solution`, `-solution-xml`, `-cmsg` and `-cmsg-xml` in a model are ignored, the server returns both documents anyway. If an option is given in the model and in `options`, cmpl decides as on the command line.
- **Files written by cmpl** (`-m`, `-fm`, `-nl`, `-matrix`, `-solutionCsv`, `-solutionAscii`) need a relative name without `..` and are part of the results.

**Precompiled problems:** cmpl itself (`cmpl -url`) sends the text of its precompiler as model, which already contains all included files, and names two of the `files` in `options`: `-i-extern <file>` with the info about extern data and `-i-opt <file>` with its options. All other files are data files then. Other clients do not need this.

Answer: `{"id": "6f1c…", "status": "waiting", "message": "…"}`

## `POST /v1/results`

```json
{"id": "6f1c…", "outputOffset": 0, "wait": 10}
```

- `outputOffset`: optional. With it the answer contains `output`, the output of cmpl and the solver from this position on, and the new `outputOffset` for the next request. Positions count Unicode characters, clients only pass the number back.
- `wait`: optional, 0 to 20 seconds. The server answers as soon as the problem has ended or, with `outputOffset`, there is new output, at the latest after this time.

```json
{"id": "6f1c…", "status": "solution", "message": "a solution has been found", "runTime": 0.05,
 "output": "…", "outputOffset": 1450,
 "messages": {"format": "CmplMessages", "status": "ok", …}, "solution": {"format": "CmplSolution", "status": "optimal", …},
 "files": {"production.csv": "…"}}
```

| `status` | |
|---|---|
| `waiting`, `running` | open |
| `solution` | there is at least one solution |
| `noSolution` | solved, but without solution, e.g. infeasible; `solution` contains the status document |
| `finished` | ended without errors and there is no solution to be expected (`check`, export with `-m`) |
| `error` | see `reason` and `message` |
| `cancelled` | by `/v1/cancel` or because nobody asked for the status for `maxPollingPause` seconds, e.g. after the client was killed |

| `reason` | |
|---|---|
| `cmpl` | errors of the model, details in `messages`. After a fatal error, e.g. a missing file, `message` contains the error; `messages` are then only present as JSON, not as XML |
| `timeLimit`, `diskLimit`, `resultLimit` | a limit of the server has been exceeded |
| `internal` | cmpl ended unexpectedly or an error of the server |

`messages`, `solution` and `files` are only present if they are not empty. With `resultFormat` `json`, `messages` and `solution` are JSON objects, the documents that cmpl writes with `-cmsg` and `-solution`; their values are exact. Otherwise they are strings with the former XML documents (`-cmsg-xml`, `-solution-xml`); there the values in `solution` have 6 significant digits, with the option `-solution-digits 17` they are exact. New programs should use JSON. All results stay available for `keepFetched` seconds after they have been fetched, so an answer that got lost can be requested again.

## `POST /v1/cancel`

`{"id": "6f1c…"}` → `{"id": …, "status": …, "message": …}`. A running problem is stopped together with its solver within moments; the status `cancelled` follows with `/v1/results`. For a problem that has already ended nothing changes.

## Rejected requests

Every problem that has been accepted is answered with HTTP 200, also `noSolution` and `error`. Other status codes mean that the request itself has been rejected: `{"status": "error", "message": "…"}`

| HTTP | |
|---|---|
| 401 | API key missing, invalid, expired or disabled |
| 404 | the problem does not exist (any more) or belongs to another key |
| 413 | request too large |
| 422 | wrong fields, file names or options |
| 426 | the client is too old, with `"reason": "clientVersion"` |
| 429 | too many open problems or requests per day for this key; also from nginx |
| 503 | queue full, try again later |

Answers without this form come from a proxy and not from the CMPL server.

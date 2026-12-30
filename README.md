# CmplServer

REST server that solves [CMPL](https://github.com/MikeSteglich/Cmpl2) models for the command line (`cmpl -onServer`), pyCmpl and Cmpl Studio. It replaces the former CmplServer and CmplGrid (XML-RPC) and follows the server of LogisticsLab: API keys, a queue with limits, polling of the results. It needs CMPL 3.

The interface is described in [docs/api.md](docs/api.md).

## Installation and start

On a Linux server (Ubuntu 22.04/24.04, Debian 12) `deploy/setupServer.sh` sets up everything: CMPL with HiGHS and SCIP, this REST server as a systemd service, the web version of Cmpl Studio, nginx with a certificate and a first API key. The DNS name must already point to the server, and the ports 80 and 443 must be open.

```bash
git clone https://github.com/MikeSteglich/CmplServer.git
cd CmplServer
sudo deploy/setupServer.sh --domain cmpl.example.org --email admin@example.org
```

The script starts the server, which from then on also starts with the machine. At the end it shows the address and the API key `admin`.

**Update:** in the same directory, with the same options as in the installation. The configuration and the API keys are kept, problems that are being solved are lost.

```bash
git pull
sudo deploy/setupServer.sh --domain cmpl.example.org --email admin@example.org
```

**Operation:**

```bash
systemctl status cmplserver                         # is the server running?
sudo systemctl restart cmplserver                   # e.g. after a change in /etc/cmplServer/cmplServer.yml
sudo journalctl -u cmplserver -f                    # messages of the server
sudo cmplserver-keys add NAME                       # a further API key
```

With `--check` the script only checks whether the setup is possible, e.g. next to other sites on the same server, and changes nothing. All options, the website with its own name and the legal pages are described in [deploy/README.md](deploy/README.md).

## Use with cmpl

```bash
cmpl -url https://cmpl.example.org -save-key        # once: asks for the API key and stores it in ~/.cmpl3/servers
cmpl model.cmpl -onServer                           # solves the model on the default server
cmpl model.cmpl -url https://other.example.org      # another server for this run, with the key stored for it
```

The first stored server becomes the default server, `cmpl -url <server-url> -default-server` changes it. The environment variable `CMPL_API_KEY` goes before the stored key.

## Start for development

Without nginx, certificate and systemd, in a checkout of this repository:

```bash
pip install -e .
sudo apt install bubblewrap                         # Linux
export CMPLHOME=/path/to/cmpl                       # with bin/cmpl and Thirdparty/
python -m cmplServer.manageKeys add my-test         # shows the key once
uvicorn cmplServer.main:app --host 127.0.0.1 --port 8008
```

```bash
curl -H "X-API-Key: $KEY" http://127.0.0.1:8008/v1/info
```

Always one worker (`--workers 1`, the default): queue and results are in the memory of the process. The settings are explained in [confs/cmplServer.yml](confs/cmplServer.yml).

## Protection of the server

Users run their own models, and a model can read files (`%include`) or make a solver write files. Each problem therefore runs in a sandbox (bubblewrap): cmpl and the solvers only see the folder of the problem, CMPL and the system libraries, no other files, no network and no other processes. Time, memory, files and output are limited, and each problem gets `solverThreads` cores.

The server does not start if the sandbox does not work. macOS has no bubblewrap: there `sandbox: none` allows development, but not a server for others; the limits for memory and cores do not apply either.

## Tests

```bash
CMPLHOME=/path/to/cmpl python -m pytest tests                              # CMPL with HiGHS and SCIP
CMPLSERVER_TEST_SANDBOX=none CMPLHOME=… python -m pytest tests             # without bubblewrap
CMPL_TEST_CLIENTS=/path/to/older/cmpl CMPLHOME=… python -m pytest tests    # also with other versions of cmpl as clients
```

## License

© 2026 Mike Steglich, Technical University of Applied Sciences Wildau, Germany

CmplServer is free software under the [GNU Affero General Public License v3](LICENSE) or any later version (AGPL-3.0-or-later). Anyone who offers a modified version as a network service must make the source code of the changes available to its users. CMPL and the solvers are separate programs with their own licenses.

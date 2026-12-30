# Setting up a CMPL server

`setupServer.sh` sets up a Linux server (Ubuntu 22.04/24.04, Debian 12): the web version of Cmpl Studio and the REST server with CMPL, HiGHS and SCIP, both behind nginx and at the same address.

```
browser                   --https--> nginx --+-- /      web app (static files of flutter build web)
cmpl, pyCmpl, Cmpl Studio --https-->         +-- /v1/   proxy to uvicorn 127.0.0.1:8008 (one worker)
```

## Requirements

- a machine or VM with root access; for https a DNS name that points to it and the open ports 80 and 443
- outgoing access to GitHub, PyPI and Let's Encrypt
- In a container (Docker, LXC), bubblewrap must be allowed to create user namespaces. The script checks this and stops otherwise.

## Setup

```bash
git clone https://github.com/MikeSteglich/CmplServer.git
cd CmplServer
sudo deploy/setupServer.sh --domain cmpl.example.org --email admin@example.org
```

| Option | Meaning |
|---|---|
| `--domain NAME` | name of the server, also for the certificate. Can be given several times, the first is the main name. Without it only http, reached by the IP address |
| `--email ADDRESS` | for Let's Encrypt, without it only http |
| `--no-tls` | no certificate, e.g. behind another proxy or for a test in the local network |
| `--cmpl DIR` | a CMPL distribution for this system (with `bin/` and `Thirdparty/`); without it the script builds CMPL itself |
| `--cmpl-branch B` | branch or tag of Cmpl2 for this build (default `DevCmpl3`). It must contain the option `-onServer` |
| `--web DIR` | a web app built elsewhere (`flutter build web`); without it the script builds it from CmplIde, with Flutter in `/opt/cmplServer/flutter` |
| `--web-branch B` | branch or tag of CmplIde for this build (default `main`). |
| `--flutter-version V` | Flutter for this build (default as in the workflow of CmplIde) |
| `--no-web` | only the REST server, without the web app |
| `--max-problems N` | problems solved at the same time (default: cores / `solverThreads`) |
| `--max-memory M` | memory of the server with all solvers, e.g. `12G` or `60%` (default `75%` of the memory). If it is used up, the system ends a solver, not the server |
| `--max-tasks N` | processes and threads of the server with all solvers (default: 200 + 100 for each problem that can be solved at the same time) |
| `--port N` | local port of the REST server behind nginx (default 8008) |
| `--site-domain NAME` | also host a website with a name of its own, see [Website](#website-with-its-own-name). Can be given several times, the other names redirect to the first |
| `--site DIR` | the files of the website; without it `website/` of CmplIde |
| `--take-name` | use the name although another site of nginx answers for all names, see below |
| `--check` | only check whether the setup is possible, without changing anything |

At the end the script shows a first API key, `admin`. It is also stored in `/etc/cmplServer/admin.key`, readable only by root.

Without a certificate, models, data and API keys are sent unencrypted. The web app then also cannot save files directly to the disk: Chrome and Edge allow this only with https (or on localhost), otherwise files are saved as downloads.

**Update:** `git pull` and the same command again. The configuration and the keys are kept, open problems are lost by the restart. Always give all `--domain` names again.

## Other programs on the same server

The CMPL server can run next to other sites and programs. First only check, nothing is changed:

```bash
sudo deploy/setupServer.sh --check --domain cmpl.example.org --email admin@example.org
```

Before the first change the script stops if

- another site of nginx has the name. Remove the name there first, or choose another one.
- another site answers for all names (`default_server`, `_`, wildcards). With `--take-name` the CMPL server gets the name, the other site keeps all the others. For this its nginx site is read last (`sites-enabled/zz-cmplserver`), because without `default_server` nginx gives requests for unknown names to the first site. An installation from an earlier version keeps its file name `cmplserver` and with it the order.
- another web server uses port 80 or 443, or another program uses port 8008 (then `--port`),
- directories or files of the same name exist that are not from this script,
- the present configuration of nginx has errors, a name is not known in the DNS, or less than 6 GB are free.

Other sites, their certificates and the global settings of nginx stay unchanged, installed packages are not updated. The certificate has a name of its own (`cmplserver`). If nginx does not accept the new site or there is no certificate, the previous state of nginx is restored. All programs share processors and memory, limit the CMPL server with `--max-problems`, `--max-memory` and `--max-tasks` if necessary.

## Website with its own name

Next to the CMPL server and the web app, the same machine can host a static website, with its own name, its own nginx site and its own certificate. This is optional; without `--site-domain` nothing is set up.

```
cmpl.example.org                            web app and /v1/, as before
example.org (www.example.org leads there)   website, files in /var/www/cmplserver_site
```

```bash
sudo deploy/setupServer.sh --domain cmpl.example.org --email admin@example.org \
     --site-domain example.org --site-domain www.example.org
```

- **DNS:** All names must point to this server before the script runs, otherwise there is no certificate. In that case the script restores the previous nginx configuration of the website; the CMPL server is already set up then.
- **Files:** They come from the directory `website/` of CmplIde (branch as for the web app, `--web-branch`), or from `--site DIR`. The script copies them as they are (without `README.md`) and builds nothing. In `.html`, `.xml` and `.txt` files it replaces `@SITE_URL@` by the address of the website and `@APP_URL@` by the address of the web app, e.g. `https://example.org`. An existing `404.html` is shown for unknown addresses.
- **Manuals:** `cmpl-manual.html` and `pycmpl-manual.html` are added.
- **Legal pages:** `impressum.html`, `datenschutz.html` (optional `impressum_en.html`, `datenschutz_en.html`) belong into `/etc/cmplServer/legal/site/`. Without a legal notice there, the one of the web app is used. The privacy policy of the web app is not used, because it describes another service.
- **Own files:** `/var/www/cmplserver_site/download/` can be filled on the server directly. An update keeps it, as long as the website has no such directory itself. Everything else in `/var/www/cmplserver_site` is replaced.
- **Update:** Give all `--site-domain` names (and `--site`) again. Without `--site-domain` the website stays as it is.
- **Remove:** `sudo rm /etc/nginx/sites-enabled/*cmplserver_site && sudo systemctl reload nginx`

## API keys

Every request needs a key, also from the web app, which asks for it. Further keys, e.g. for a course or a person:

```bash
sudo cmplserver-keys add course-2027 --expires 2027-03-31 --maxOpenProblems 30
sudo cmplserver-keys list
sudo cmplserver-keys disable course-2027        # enable, remove
```

A key is shown only when it is created, `apiKeys.yml` contains only its hash. The server takes over changes without a restart.

On your own computer:

```bash
cmpl -url https://cmpl.example.org -save-key          # asks for the key and stores it
cmpl model.cmpl -onServer                             # the first stored server is the default server
```

## Operation

| | |
|---|---|
| Service | `systemctl status cmplserver`, `journalctl -u cmplserver -f` |
| Settings | `/etc/cmplServer/cmplServer.yml`, then `sudo systemctl restart cmplserver`. After a change of `maxRequestSize` run the script again, because nginx has this limit too |
| Logs | `/var/log/cmplServer/` |
| Programs | `/opt/cmplServer` (`cmpl/`, `venv/`) |
| Web app | `/var/www/cmplserver`, with the manual `cmpl-manual.html` |
| Legal pages | `/etc/cmplServer/legal/`, see below |
| nginx | `/etc/nginx/sites-available/cmplserver` |
| Website (optional) | `/var/www/cmplserver_site`, nginx `/etc/nginx/sites-available/cmplserver_site` |

`maxMemory` is a limit per process, `maxProcesses` per problem. `totalMemory` and `totalProcesses` apply to the server with all problems (`MemoryMax` and `TasksMax` of the service). `--max-memory` and `--max-tasks` write them to the settings, where an update keeps them; after a change by hand run the script again. With little memory, reduce `maxMemory` or `maxProblems`.

## Legal notice and privacy policy

Whoever offers the web version to others usually needs both. They belong to the operator and are not part of the programs. Templates and a guide are in [`legal/` of CmplIde](https://github.com/MikeSteglich/CmplIde/tree/main/legal). Put the filled pages into `/etc/cmplServer/legal/`:

- `impressum.html`, `datenschutz.html`
- `impressum_en.html`, `datenschutz_en.html` (optional)

Each run of `setupServer.sh` copies them into the web app, which then shows the links. After a change of a page, either run the script again or copy the page as well:

```bash
sudo cp /etc/cmplServer/legal/*.html /var/www/cmplserver/
```

## Sandbox

Each problem runs in bubblewrap and sees neither other files nor the network. For this the user `cmplserver` needs user namespaces:

- **Ubuntu 24.04** allows them only to programs with an AppArmor profile. If necessary, the script creates `/etc/apparmor.d/cmplserver-bwrap`. The profile applies to `/usr/bin/bwrap` as a whole, so also to other users of the machine.
- `NoNewPrivileges`, `ProtectKernelTunables` and similar settings are missing in the unit on purpose: they would prevent the profile or the `/proc` of the sandbox.

If the sandbox does not work, the server does not start. The reason is shown by `journalctl -u cmplserver`.

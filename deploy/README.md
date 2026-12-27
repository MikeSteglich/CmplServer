# Einen CMPL-Server einrichten

`setupServer.sh` richtet einen Linux-Server (Ubuntu 22.04/24.04, Debian 12) ein: CMPL mit HiGHS und SCIP und den REST-Server als systemd-Dienst hinter nginx.

```
cmpl -url, pyCmpl, Cmpl Studio --https--> nginx --- /v1/ --> uvicorn 127.0.0.1:8008 (ein Worker)
```

## Voraussetzungen

- ein Rechner oder eine VM mit Root-Zugang, für https ein DNS-Name, der darauf zeigt, und die offenen Ports 80 und 443
- ausgehender Zugriff auf GitHub, PyPI und Let's Encrypt
- In einem Container (Docker, LXC) muss bubblewrap eigene User-Namespaces anlegen dürfen. Das Skript prüft das und bricht sonst ab.

## Einrichten

Dieses Repository auf den Server holen und darin:

```bash
sudo deploy/setupServer.sh --domain cmpl.example.org --email admin@example.org
```

| Option | Bedeutung |
|---|---|
| `--domain NAME` | Name des Servers, auch für das Zertifikat. Mehrfach angebbar, der erste ist der Hauptname. Ohne ihn nur http über die IP-Adresse |
| `--email ADRESSE` | für Let's Encrypt, ohne sie nur http |
| `--no-tls` | kein Zertifikat, z. B. hinter einem anderen Proxy oder zum Test im lokalen Netz |
| `--cmpl DIR` | eine fertige CMPL-Distribution für dieses System (mit `bin/` und `Thirdparty/`), ohne die Option baut das Skript CMPL selbst |
| `--cmpl-branch B` | Branch oder Tag von Cmpl2 für diesen Bau (Default `DevCmpl3`) |
| `--max-problems N` | gleichzeitige Rechnungen (Default: Kerne / `solverThreads`) |

Am Ende zeigt das Skript einen ersten API-Key `admin`. Er steht auch in `/etc/cmplServer/admin.key`, nur für root lesbar.

Ohne Zertifikat gehen Modelle, Daten und API-Keys unverschlüsselt durchs Netz.

**Aktualisieren:** `git pull` und dasselbe Kommando noch einmal. Konfiguration und Keys bleiben erhalten, offene Rechnungen gehen beim Neustart verloren. Immer alle `--domain` wieder angeben.

## API-Keys

Jede Anfrage braucht einen Key. Weitere Keys, z. B. je Kurs oder je Person:

```bash
sudo cmplserver-keys add kurs-ws26 --expires 2027-03-31 --maxOpenProblems 30
sudo cmplserver-keys list
sudo cmplserver-keys disable kurs-ws26        # enable, remove
```

Der Key wird nur beim Anlegen angezeigt, in `apiKeys.yml` steht nur sein Hash. Der Server übernimmt Änderungen ohne Neustart.

Auf dem eigenen Rechner:

```bash
cmpl -url https://cmpl.example.org -save-key          # fragt nach dem Key und speichert ihn
cmpl modell.cmpl -url https://cmpl.example.org
```

## Betrieb

| | |
|---|---|
| Dienst | `systemctl status cmplserver`, `journalctl -u cmplserver -f` |
| Einstellungen | `/etc/cmplServer/cmplServer.yml`, danach `sudo systemctl restart cmplserver`. Nach einer Änderung von `maxRequestSize` das Skript noch einmal starten, weil auch nginx die Grenze kennt |
| Protokoll | `/var/log/cmplServer/` |
| Programme | `/opt/cmplServer` (`cmpl/`, `venv/`) |
| nginx | `/etc/nginx/sites-available/cmplserver` |

Speicherbedarf: höchstens etwa `maxProblems` × `maxMemory`. Bei wenig Arbeitsspeicher `maxMemory` oder `maxProblems` senken.

## Sandbox

Jede Rechnung läuft in bubblewrap und sieht weder andere Dateien noch das Netz. Dafür braucht der Benutzer `cmplserver` eigene User-Namespaces:

- **Ubuntu 24.04** erlaubt sie nur Programmen mit AppArmor-Profil. Falls nötig, legt das Skript `/etc/apparmor.d/cmplserver-bwrap` an. Das Profil gilt für `/usr/bin/bwrap` insgesamt, also auch für andere Benutzer des Rechners.
- In der Unit fehlen `NoNewPrivileges`, `ProtectKernelTunables` und Ähnliches mit Absicht: Sie verhindern das Profil oder das eigene `/proc` der Sandbox.

Läuft die Sandbox nicht, startet der Server nicht. Die Ursache steht in `journalctl -u cmplserver`.

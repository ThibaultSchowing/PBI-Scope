# Analysis Container Guide

The analysis container is the recommended way to consume PBI-Scope data.

---

## ⚠️ Security notice

The analysis container starts Jupyter Lab with **all authentication disabled**:

- No token (`--IdentityProvider.token=`)
- No password (`--IdentityProvider.password=`)
- No XSRF protection (`--ServerApp.disable_check_xsrf=True`)

XSRF (Cross-Site Request Forgery) protection is the browser-level safeguard that
prevents malicious web pages from silently executing code in your Jupyter kernels.
Disabling it means **any page that can reach port 8888 can run arbitrary code**.

This configuration is intentional for **local or SSH-tunnelled development only**.

| Scenario | Safe? |
|---|---|
| Localhost only (port not exposed) | ✅ Safe |
| SSH tunnel from your laptop to the server | ✅ Safe |
| Server port 8886 open to the internet | ❌ **Dangerous** |
| Server on a shared/untrusted LAN | ❌ **Risky** |

**Before exposing the container to a shared or internet-facing network:**

1. Set a real token and/or password:
   - `--IdentityProvider.token=<your-secret>` (token-based access), **or**
   - `--IdentityProvider.password=<hashed-password>` (use `jupyter server password` to generate the hash).
2. Remove `--ServerApp.disable_check_xsrf=True`.
3. Place the service behind a reverse proxy (nginx, Caddy, …) with TLS.

The broader infrastructure (no HTTPS, no network isolation by default) is not production-hardened.
Treat it as a researcher workstation tool, not a public service.

---

## Access options

### Preferred: VS Code Dev Containers (local server)

If the container is running **on your local machine**, use
**VS Code Remote – Containers / Dev Containers** to attach directly to the
`analysis` service. This gives you a full IDE (editor, terminal, debugger,
extensions) inside the container.

Requirements: VS Code, the
[Dev Containers extension](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers).

```bash
# Start the container (from your repo root)
docker compose up -d analysis

# In VS Code: open the Command Palette (Ctrl+Shift+P / Cmd+Shift+P)
# → "Dev Containers: Attach to Running Container…"
# → select pbi-analysis
```

Once attached, open `/workspace` — this is the bind-mounted `./notebooks` directory.

---

### Remote server — VS Code via SSH + Dev Containers

If the analysis container is running on a **remote server**, follow these steps.

#### Requirements

- VS Code with two extensions installed locally:
  - [Remote – SSH](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-ssh)
  - [Dev Containers](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.remote-containers)
- SSH access to the remote server
- The `pbi-analysis` container already running on the remote server
  (`docker compose up -d analysis`)

#### Step 1 — Connect to the remote server via SSH

1. Open the Command Palette → **"Remote-SSH: Connect to Host…"**.
2. Enter `user@your-server` (or pick a pre-configured host from `~/.ssh/config`).
3. VS Code opens a new window connected to the remote server.

#### Step 2 — Attach to the running container

1. In the Remote-SSH window, open the Command Palette →
   **"Dev Containers: Attach to Running Container…"**.
2. Select **`/pbi-analysis`** from the list.
3. VS Code opens another window that is now **inside the container**.

#### Step 3 — Open your notebooks

- Open the folder `/workspace` — this is the bind-mounted `./notebooks` directory
  on the **remote server**.
- If you have a **local clone** of the repository on the server, the `./notebooks`
  directory is already in place and bind-mounted into the container. Edit notebooks
  from within the attached VS Code window (which runs inside the container) and
  commit/push via git on the server as usual.
- If you only have a **copy of the notebooks** (not a full server-side clone),
  copy them to the `./notebooks` directory on the server first — that directory
  is what the container sees as `/workspace`.

#### Step 4 — Install extensions inside the container (optional)

After attaching, VS Code may prompt you to install your usual extensions inside
the container (Python, Jupyter, Pylance, etc.). These installs persist in the
container image layer; reinstalling after a container rebuild is normal.

#### Tip — Working with a local copy of the notebooks

If you do not have SSH access to push files directly, use `scp` or `rsync`:

```bash
# Copy a local notebook to the server's notebooks directory
scp my_analysis.ipynb user@your-server:/path/to/PBI-Scope/notebooks/

# Sync the entire local notebooks folder to the server
rsync -avz ./notebooks/ user@your-server:/path/to/PBI-Scope/notebooks/
```

---

### Stable fallback: Jupyter Lab via SSH tunnel

Start the container and open an SSH tunnel:

```bash
# On the remote server
docker compose up -d analysis

# On your local machine
ssh -L 8888:localhost:8886 user@your-server
```

Then open `http://localhost:8888` in your local browser.

> Docker maps server port 8886 to Jupyter's container port 8888. The SSH tunnel
> forwards local port 8888 to the server's port 8886.
> Traffic never leaves the encrypted SSH connection, so this is safe even though
> Jupyter authentication is disabled.

!!! tip "API Access"
    You can also access the REST API remotely via SSH tunnel (`ssh -L 8000:localhost:8000 ...`). To access Jupyter, the API, and the optional n8n example through one tunnel, use `ssh -L 8888:localhost:8886 -L 8000:localhost:8000 -L 5678:localhost:5678 user@your-server`.
    See [Remote Access](../api/overview.md#remote-access) in the API Reference.

---

## Running out of RAM

Large joins, and pulling many sequences into one variable, can exhaust the
machine's RAM — the operating system then stops the process, usually without an
error message in the notebook. Filter in SQL, pass `limit`, and use the
iterator and streaming-dataset patterns, which keep RAM use flat however many
records you read. For how much RAM each access path actually needs, see
[Requirements](installation.md#requirements).

## Quick Python start

```python
from pbi import quick_connect

retriever = quick_connect()   # finds the database, FASTA indexes and host mapping
retriever.get_phage_metadata("Source_DB = 'RefSeq'", limit=5)
```

Metadata queries are cheap. The FASTA indexes load the first time a method needs a sequence — the
phage index in about a minute, the protein index in about 17 minutes and ~43 GB of RAM. Nothing
opens the protein index on your behalf: it waits for the first call that asks for a protein
sequence, and logs a warning naming the cost just before it starts, so an accidental call can be
interrupted. `get_stats()` no longer counts it, so an overview costs a minute rather than a quarter
of an hour.

## Where to start

The [Notebooks](../notebooks.md) page says which notebook answers which question. For a first
session: `05_end_to_end_walkthrough`, then `01_database_exploration` and `02_sequence_retrieval`.

Running or re-running the pipeline itself is covered in the [Command reference](../reference/commands.md#running-the-pipeline).

# ssh-anywhere

Expose a local SSH server through a temporary Cloudflare Quick Tunnel. The CLI prints an SSH command to run on the client.

## Install

Requires Python 3.10+ and [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/) on the host. The client needs `ssh` and `cloudflared` on `PATH`.

```sh
python -m pip install https://github.com/hycarbon-b/ssh-anywhere/releases/download/v0.1.0/ssh_anywhere-0.1.0-py3-none-any.whl
```

## Usage

With `sshd` running on the host:

```sh
python -m ssh_anywhere --user alice
```

Replace `alice` with your SSH username. The default target is `127.0.0.1:22`. Use `--port` for a different port, or `--sshd-config` to start `sshd` with an existing loopback-only configuration.

Copy the printed command to the client. If it returns `EOF` right after startup, wait a few seconds and retry. Press `Ctrl+C` on the host to close the tunnel.

The tunnel is public; the hostname is not a credential. Use SSH key authentication and verify the server's host key on first connection.

## Colab

Download the [example notebook](https://github.com/hycarbon-b/ssh-anywhere/releases/download/v0.1.0/colab-ssh.ipynb) and upload it to Colab. It starts a separate `sshd` and accepts only the public key you provide. Run it only where SSH is permitted; see [Colab's runtime restrictions](https://research.google.com/colaboratory/faq.html#disallowed-activities).

## Python API

```python
from ssh_anywhere import open_tunnel

with open_tunnel(port=22) as tunnel:
    print(tunnel.ssh_command("alice"), flush=True)
    tunnel.wait()
```

## License

[MIT](LICENSE)

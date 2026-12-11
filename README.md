# ssh-anywhere

用一条 Python 命令，把本机 SSH 服务经 `cloudflared` Quick Tunnel 临时共享出去。终端会打印一条可复制的 SSH 命令，不需要开放入站端口，也不需要 Cloudflare 账号。Python 包没有第三方运行时依赖。

## 先试 Colab

下载 [Colab 示例 Notebook](https://github.com/hycarbon-b/ssh-anywhere/releases/download/v0.1.0/colab-ssh.ipynb)，在 Colab 选择「文件 → 上传笔记本」打开。在有正额计算单元余额的付费 Colab 托管运行时，或你控制且允许 SSH 的 Debian/Ubuntu 本地运行时中执行（在使用 systemd 的自管机器上，请先自行安装 OpenSSH 服务端）。Google 禁止在无正额计算单元余额的免费托管运行时使用 SSH shell；见 [Colab 使用限制](https://research.google.com/colaboratory/faq.html#disallowed-activities)。本示例不会绕过平台限制、保活或恢复被回收的运行时。

示例只接受一个由你提供的 SSH 公钥，创建非 root 登录用户，并启动只监听 `127.0.0.1:2222` 的独立 `sshd`。私钥留在连接端。最后一个单元会输出连接命令；在你的电脑上运行它，保持该单元运行即可。中断单元关闭隧道。Notebook 会从 GitHub Release 安装 Python 包。连接端也要安装 OpenSSH 客户端和 [cloudflared](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/)，并将它们加入 `PATH`。

## 在自己的机器上运行

需要 Python 3.10+、[cloudflared](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/) 以及已配置好账号和公钥的 OpenSSH 服务端。在被连接的机器上运行（从 GitHub Release 安装，未上架 PyPI）：

```sh
python -m pip install "https://github.com/hycarbon-b/ssh-anywhere/releases/download/v0.1.0/ssh_anywhere-0.1.0-py3-none-any.whl"
python -m ssh_anywhere --user alice
```

默认转发 `127.0.0.1:22`，也可用 `--port 2222` 或 `--host ::1`。`ssh-anywhere` 是等价的终端命令。如果还没启动 `sshd`，可以让工具用你准备好的配置运行独立的 OpenSSH 进程：

```sh
python -m ssh_anywhere --sshd-config ./sshd_config --port 2222 --user alice
```

这个配置必须只监听目标回环地址与端口，例如 `ListenAddress 127.0.0.1:2222`，并准备好主机密钥和登录公钥。运行权限仍由系统 OpenSSH 决定；工具不提权、不修改系统服务或防火墙。

启动后会打印类似：

```sh
ssh -o "ProxyCommand=cloudflared access ssh --hostname %h" -l alice your-random-name.trycloudflare.com
```

在**连接端**运行实际打印的命令，不要用示例域名。上述 `ProxyCommand` 是必需的：Quick Tunnel 并未在这个域名上提供一个可直接连接的公网 SSH 端口。若使用非默认私钥，在 `ssh` 后加 `-i /path/to/private_key`。首次连接时，通过可信渠道核对 SSH 服务器的主机密钥指纹。若刚打印命令就遇到 `EOF`，等十几秒再试，域名路由可能尚未生效。`--verbose` 可查看隧道日志，`--timeout 90` 可延长注册等待时间。

Quick Tunnel 域名 **不是** 密码，知道域名的人都能访问 SSH 登录入口。建议只开公钥登录、禁止 root 登录；没有 Cloudflare Access 登录策略。不要把它用于生产环境或长期暴露 SSH。终端按 `Ctrl+C`，或退出下面的 Python 上下文后，程序会关闭它启动的进程；已有系统 SSH 服务不受影响。重启隧道通常会换域名。

## Python API

```python
from ssh_anywhere import open_tunnel

with open_tunnel(port=22, timeout=60) as tunnel:
    print(tunnel.ssh_command("alice"), flush=True)
    tunnel.wait()
```

## 开发

```sh
python -m pip install -e .
python -m unittest discover -s tests -v
```

测试不需要联网或安装 cloudflared。许可证：[MIT](LICENSE)。

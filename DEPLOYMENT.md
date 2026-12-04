# 部署指南

一步步把 gost proxy manager 部署起来。本文档偏"动手做",架构/设计原理看
`docs/specs/2026-12-04-gost-proxy-manager-design.md`,环境变量/安全细节的完整参考
看 `README.md`——这里只给你按顺序照做的步骤。

> **在正式用于生产之前,必须完成第 6 步(真机验证)。**
> 这个项目从头到尾的所有自动化测试都是用假的 gost(stub)跑的,从来没有在真实的
> gost 二进制上验证过。代码逻辑已经对照 gost 的真实源码核对过,理论上是对的,但
> "理论上对"不等于"真机跑通"。跳过这一步直接上生产是有风险的。

---

## 0. 准备工作

- 一台能跑中控服务的机器(Linux/Windows 都行,只要有 Python 3.10+)。
- 至少一台干净的 **Ubuntu 22.04** 服务器用来当节点(转发流量的那台机器)。
- 中控服务器和节点之间网络能互通(节点要能访问中控的 HTTP 端口)。
- 如果中控服务器要暴露在公网,强烈建议配 HTTPS(见第 8 步),否则装机过程中
  任何能看到这段网络流量的人都能拿到 root 权限,不只是偷个密码而已。

---

## 1. 部署中控服务器

全新的服务器(尤其是精简版镜像)可能连 `git` 和 `python3-venv` 都没装,先确认一下:

```bash
# Debian/Ubuntu 系统缺什么就装什么
apt update
apt install -y git python3-venv python3-pip
```

然后开始部署:

```bash
git clone https://github.com/rickykazaf/proxy_manager.git
cd proxy_manager

python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

pip install -r server/requirements.txt
```

生成一个真的随机密钥,不要用默认值:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

把下面这几个环境变量设好(把尖括号里的内容换成你自己的):

```bash
export GPM_ADMIN_USERNAME=admin
export GPM_ADMIN_PASSWORD='<一个长且随机的密码>'
export GPM_SECRET_KEY='<上面生成的那串随机字符串>'
export GPM_CENTRAL_URL='http://<中控服务器的IP或域名>:8000'   # 节点靠这个地址找中控
export GPM_DB_PATH=/var/lib/gpm/gpm.db
```

> `GPM_CENTRAL_URL` 很关键:新节点的装机命令里会把这个地址直接拼进去,
> 节点就是靠它回连中控。写错了节点永远连不上。

先跑起来确认没问题:

```bash
mkdir -p /var/lib/gpm
uvicorn server.app.main:app --host 0.0.0.0 --port 8000
```

浏览器打开 `http://<中控IP>:8000/admin/`,用刚才设的用户名密码登录,能看到空的
节点列表就说明部署成功了。`Ctrl+C` 停掉,下一步把它做成系统服务常驻。

### 1.1 用 systemd 常驻运行(推荐,Linux 上)

```bash
sudo tee /etc/systemd/system/gpm-central.service <<'EOF'
[Unit]
Description=GOST Proxy Manager - Central Server
After=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/gost-proxy-manager
EnvironmentFile=/etc/gpm/env
ExecStart=/opt/gost-proxy-manager/.venv/bin/uvicorn server.app.main:app --host 0.0.0.0 --port 8000 --workers 4
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
```

把第 1 步设的那几个环境变量写进 `/etc/gpm/env`(格式是 `KEY=VALUE`,一行一个,
不要加 `export`),权限设成 600(里面有密钥):

```bash
sudo mkdir -p /etc/gpm
sudo tee /etc/gpm/env <<EOF
GPM_ADMIN_USERNAME=admin
GPM_ADMIN_PASSWORD=<你的密码>
GPM_SECRET_KEY=<你的密钥>
GPM_CENTRAL_URL=http://<中控IP或域名>:8000
GPM_DB_PATH=/var/lib/gpm/gpm.db
EOF
sudo chmod 600 /etc/gpm/env

sudo systemctl daemon-reload
sudo systemctl enable --now gpm-central
sudo systemctl status gpm-central
```

`--workers 4` 是为了撑住 `get_proxies` 接口的高并发——每个 worker 自己维护一份
内存缓存,定期从 SQLite 同步,所以多开几个 worker 是安全的。

---

## 2. 改掉默认密码,确认登录

浏览器打开 `${GPM_CENTRAL_URL}/admin/login`,用你设的 `GPM_ADMIN_USERNAME`/
`GPM_ADMIN_PASSWORD` 登录。如果启动日志里看到类似
`UserWarning: GPM_ADMIN_PASSWORD not set, using insecure default` 的警告,
说明环境变量没生效,回去检查第 1 步。

---

## 3. 新增一台节点

1. 在后台点 **Nodes** → **Add node**。会生成一条一次性的注册 token(15分钟内
   有效)和一条现成的装机命令,长这样:

   ```bash
   curl -fsSL http://<中控IP>:8000/install/install.sh | sudo bash -s -- \
     --central-url http://<中控IP>:8000 --token <一长串token>
   ```

2. 登录到那台干净的 Ubuntu 22.04 服务器,把上面这条命令整个复制粘贴执行
   (必须用 root,脚本里会自己检查)。

3. 脚本会自动做这几件事,不需要你手动干预:
   - 装 `python3`/`curl`/`tar`(如果机器上没有的话)
   - 下载并安装 gost 3.1.0 二进制到 `/usr/local/bin/gost`
   - 从中控下载 agent 代码包,装到 `/opt/gost-agent`
   - 写 `/etc/gost-agent/env`(存着这台机器的身份凭证,权限600)
   - 装两个 systemd 服务:`gost.service`(真正转发流量的 gost 进程,管理
     接口和监控指标都只监听在 `127.0.0.1`,不对外)、`gost-agent.service`
     (定时去中控拉取规则并同步到 gost)

4. 装完之后回到后台的 Nodes 页面,应该能看到这台机器出现了,状态是
   **online**(一般几秒内就会变成在线,如果一直是离线,看第 7 步排查)。

---

## 4. 给节点加一条转发规则

进入刚注册的节点详情页,点 **Add rule**,填:

- **本地监听端口**(比如 `7878`)——外部客户端连这个端口
- **目标地址/端口**(比如 `upstream.example.com` / `10000`)——流量实际转发
  到这里
- **用户名/密码模板**——填死值就是固定账号密码;填 `{session}`、
  `{eng:6-8}`、`{num:6-8}` 这种占位符,每次调 `get_proxies` 接口都会随机
  生成一组新的

保存后规则会先显示"等待生效",agent 下一次轮询(默认5秒一次)拉到这条规则、
真的在 gost 里加上去并确认成功之后,状态会变成 **live**——只有 live 的规则
才会被 `get_proxies` 接口返回,没 live 的规则不会被派发出去(所以不会有
"后台看着像启用了但其实根本没转发"这种情况)。

---

## 5. 创建 apikey,测一下对外接口

后台 **API Keys** 页面新建一个 key,然后:

```bash
curl -H "X-Api-Key: <你的key>" http://<中控IP>:8000/api/get_proxies
```

规则是 live 状态的话,应该返回类似:

```json
{"proxy": "u:p@<节点IP>:7878"}
```

拿这个 `user:pass@ip:port` 实际去连一下,确认真的能通、真的转发到了目标地址——
这一步其实就是第6步"真机验证"的一部分,下面展开说。

---

## 6. 【必做】真机验证清单

这是整个项目唯一没被自动化测试覆盖、也是风险最高的一环。按下面这个清单走一遍:

- [ ] 节点注册后,`systemctl status gost-agent` 和 `systemctl status gost`
      都是 `active (running)`,没有反复重启。
- [ ] `journalctl -u gost-agent -f` 跟踪日志,确认每一轮轮询都正常完成,没有
      连续报错(比如 `GostClientError`、`CentralClientError`)。
- [ ] 后台看那条规则真的变成了 **live**(不是卡在"等待生效")。
- [ ] 用第5步的方式实际连一下 `get_proxies` 返回的 `ip:port`,确认流量真的
      被转发到了目标地址(比如用 `curl -x socks5://user:pass@ip:port ...`
      或者对应协议的客户端测一下,取决于你的目标服务是什么协议)。
- [ ] 故意在后台把这条规则删掉或停用,等一个轮询周期(5秒多),确认:
      1) `get_proxies` 不再返回它;2) 节点上 `gost -v` 或者看 gost 的
      `/config/services`(`curl 127.0.0.1:18080/config/services`,只能在
      节点本机上测)确认这条转发规则真的被删掉了,不是后台显示删了但节点
      上还在跑。
- [ ] 改一下已有规则的目标端口,确认节点上的转发也跟着变了(不是继续转发
      到旧地址)。
- [ ] 过几分钟回头看后台的"速率"字段,确认不是一直显示 0(如果一直是 0,
      说明流量统计没正常跑起来,去查 agent 日志)。

这几项全过了,才算这套系统真正在生产环境里跑通了。

---

## 7. 常见问题排查

| 现象 | 大概率原因 / 排查方式 |
|---|---|
| 节点装完后台一直显示离线 | 节点能不能访问 `GPM_CENTRAL_URL`?在节点上 `curl <central-url>/install/install.sh` 测一下网络通不通 |
| 节点在线但规则一直"等待生效" | 节点上 `journalctl -u gost-agent -f` 看报错;常见是 gost 进程没启动好,`systemctl status gost` 看一下 |
| `get_proxies` 返回 503 | 说明当前没有任何"在线节点 + live规则"的组合,去后台确认节点和规则的状态 |
| 新建/编辑规则报 422 | 大概率是端口范围不对、同一节点上端口重复、或者账号密码模板里的占位符写错了(比如 `{eng:8-6}`,前面数字要小于等于后面) |
| 装机脚本中途失败 | 脚本用了 `set -euo pipefail`,任何一步失败都会老实地停下来报错,看报错信息对应到哪一步(装依赖/下载gost/下载agent包/装systemd服务) |

---

## 8. 要不要上 HTTPS

默认是纯 HTTP,节点和中控之间、装机过程中传的凭证都是明文的——这是这套系统
一开始就接受的权衡,但实际风险比"密钥可能被截获"更大:装机过程是
`curl | sudo bash`,如果走明文 HTTP,任何在网络链路上的人都能篡改下载内容,
在节点上拿到 **root 权限**,不只是偷个密钥。

如果你的中控服务器和节点不是在完全可信的内网里,建议:

1. 在中控服务器前面加一层 TLS(比如 nginx/Caddy 做反向代理,申请个证书)。
2. 把 `GPM_CENTRAL_URL` 改成 `https://...`。
3. 装机命令里的 `curl` 就会自动走 HTTPS,不用改代码。

> 如果中控服务器放在反向代理后面,还要注意:节点注册时记录的"节点IP"默认
> 取的是直连请求的来源 IP,过了反向代理之后会变成代理自己的IP(所有节点看着
> IP都一样,会导致 `get_proxies` 返回错误的地址)。要么让节点直连中控的
> `/api/register` 接口(绕开代理),要么配置代理和 uvicorn 把真实客户端IP
> 传过去(uvicorn 的 `--proxy-headers --forwarded-allow-ips=<代理IP>`),
> 装完一个节点后一定去后台确认记录的IP对不对。

---

## 9. 升级流程

agent 和中控服务端要一起升级,不能只升级一边——新版服务端要求 agent 主动
上报"这条规则是否真的在 gost 里跑起来了",老版本 agent 不会上报这个字段,
会导致它管理的所有规则永远显示不了 live 状态。

### 9.1 更新中控服务器

一条命令搞定(拉代码 + 装依赖 + 重启 `gpm-central` 服务):

```bash
cd proxy_manager
./update.sh
```

(如果 `./update.sh` 报 `Permission denied`,用 `bash update.sh` 代替即可。)

如果还没按 1.1 配 systemd 服务(还在前台跑 `uvicorn`),`update.sh` 会拉代码、
装依赖,但没法帮你重启前台进程——它会提示你手动 `Ctrl+C` 再重新跑一次启动命令。

> 节点装机用的 agent 代码包(`/install/agent-bundle.tar.gz`)是中控进程
> **启动时**打包一次、缓存住的,不是每次请求都重新打包。不重启进程,
> 新节点拿到的仍然是旧代码——这也是为什么 `update.sh` 最后一步一定要重启服务。

### 9.2 更新节点

**只更新 agent 代码**(最常见的情况,比如修了 agent 的某个 bug):不需要
重新跑整个装机脚本,也不需要新 token:

```bash
curl -fsSL http://<中控地址>:8000/install/agent-bundle.tar.gz | tar -xzf - -C /opt/gost-agent
systemctl restart gost-agent
```

**更新 gost 二进制本身**(比如换了 `install.sh` 里 `GOST_VERSION` 指向的
版本):装机脚本检测到 `/usr/local/bin/gost` 已存在就会跳过下载,所以要
手动换掉:

```bash
systemctl stop gost
rm -f /usr/local/bin/gost
# 去后台生成一个新 token(这台机器已经注册过,其实用不上,但脚本的参数是必填的)
curl -fsSL http://<中控地址>:8000/install/install.sh | sudo bash -s -- \
  --central-url http://<中控地址>:8000 --token <有效token>
systemctl start gost
```

重新跑装机脚本不会把这台机器当成新节点——agent 本地已经存着自己的注册信息
(`/etc/gost-agent/node.json`),会优先复用,不会重新注册、也不会在后台
生成重复的节点记录。

---

## 已知遗留项(不影响基本使用,但部署前应该知道)

- gost 自己的管理接口(`127.0.0.1:18080`)在节点本机没有账号密码保护——
  本机其他进程理论上能调它,目前只靠"只监听 127.0.0.1"这一层隔离。
- 装机脚本只认 `linux-amd64`,ARM 架构的服务器用不了。
- 超时时间(agent 请求的默认10秒超时)和"在线判定阈值"(默认15秒)没有
  精细配合,极端情况下可能导致 `get_proxies` 短暂把某条规则判断成"不在线"
  又恢复——概率低,不影响正常使用。

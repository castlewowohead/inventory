# Inventory 服务器部署（单机演示）

本文按 **一台 Linux 服务器 + 一个域名** 写，部署范围是本仓库的 `backend/` 和 `frontend/`。它适合给导师访问和试用；目前不是多租户生产方案。示例路径为 `/srv/inventory`，域名为 `inventory.example.com`，执行前替换成自己的值。以下命令在服务器的 Bash 中执行，`YOUR_USER` / `YOUR_GROUP` 换成实际的非 root 登录用户名及其主用户组。

项目目前用 SQLite、服务器本地文件存储、Flask API、uni-app H5 前端。后端没有应用级登录或权限隔离；**必须在网站入口同时保护前端、`/api/` 和 `/health`**，并使用 HTTPS。下面采用 Nginx Basic Auth，账号密码仅用于这台演示站点。不要直接把 `python app.py` 或 5000 端口暴露到公网；Flask 开发服务器也不用于部署。[Flask 部署说明](https://flask.palletsprojects.com/en/stable/deploying/)

## 1. 准备服务器和源码

准备有 sudo 权限的 Linux 服务器、指向该服务器的域名、Python **3.13**、Node.js **24** 和 npm。3.13 / 24 是当前项目本地验证过的版本；若使用其他版本，先重新安装依赖并跑构建和测试。Ubuntu 系统还需 Git、Nginx、`htpasswd`：

```bash
sudo apt update
sudo apt install -y git nginx apache2-utils
python3.13 --version
node --version
npm --version
```

部署对象就是仓库里的 `backend/` 和 `frontend/` 两个目录。若仓库是 Private，服务器须有读取权限；可给仓库配置只读 [GitHub Deploy Key](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/managing-deploy-keys)。不要把 GitHub 密码或令牌写进命令、文档或 `.env`。

```bash
sudo install -d -m 755 -o "$USER" -g "$(id -gn)" /srv/inventory
git clone git@github.com:OWNER/REPO.git /srv/inventory
cd /srv/inventory
```

## 2. 安装后端并配置数据库

在 `backend/` 下创建虚拟环境，安装运行依赖及 Gunicorn。项目的 `requirements.txt` 尚未包含 Gunicorn，因此这里单独安装；发布前应记录实际安装版本。Gunicorn 用来加载 `app.py` 导出的 `app`，不运行 Flask 开发服务器。[Flask 的 Gunicorn 用法](https://flask.palletsprojects.com/en/stable/deploying/gunicorn/)

```bash
cd /srv/inventory/backend
python3.13 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install gunicorn
cp .env.example .env
chmod 600 .env
```

编辑 `backend/.env`，至少设定：

```dotenv
APP_ENV=production
SECRET_KEY=换成独立生成的随机值
DATABASE_URL=sqlite:///var/inventory.db
FILE_STORAGE_DIR=var/uploads
UPLOAD_MAX_BYTES=20971520
OCR_PROVIDER=fake
OCR_WORKER_MODE=thread
OCR_WORKER_THREADS=2
HOST=127.0.0.1
PORT=5000
```

可用 `.venv/bin/python -c 'import secrets; print(secrets.token_hex(32))'` 生成 `SECRET_KEY`。`APP_ENV=production` 会拒绝占位 `SECRET_KEY`；`.env`、`backend/var/`、上传原件和 SQLite 数据库都不能推到 GitHub。

上面这份 `.env` 里 `OCR_PROVIDER=fake`，站点可以演示上传、整理、手工录入、表格导入与审核入账，但「拍照自动识别」出来的是明确标识的演示数据。要接真实识别，见下一节。

先迁移数据库。相对 SQLite 路径会按 `backend/` 解析，默认数据库落在 `backend/var/inventory.db`；原件落在 `backend/var/uploads/`。

```bash
.venv/bin/python -m alembic upgrade head
```

## 3. 识别服务：现在用的是什么、要换该动哪里

### 现在这套是什么

- **服务商：阿里云百炼 Model Studio（配置里写作 `dashscope`）。** 这是整个项目唯一一个会产生外部调用费用的依赖，代码里没有第二个付费服务。
- **调用方式**：OpenAI 兼容的 `POST {OCR_BASE_URL}/chat/completions`，`Authorization: Bearer <key>`，单据图片以 base64 `image_url` 放进消息体，响应按 `choices[0]` 解析。
- **模型**：`OCR_MODELS=qwen3.5-ocr,qwen3-vl-plus`。两个模型**并行**读同一页，逐字段裁决——两边一致才预填，分歧的字段置 `UNREADABLE` 交给人填。名单里第一个是主模型，第二个是第二意见。
- **域名**：`OCR_BASE_URL` 取自百炼控制台「业务空间管理」页的 API Host 列，形如 `https://{WorkspaceId}.{region}.maas.aliyuncs.com/compatible-mode/v1`。代码**故意不提供默认值**：老域名 `dashscope.aliyuncs.com` 自 2026-09-30 起不再支持新功能，猜一个默认值的后果是「连上了，但走的是将被弃用的那条路」，而且不报错。
- **没有凭据时**：保持 `OCR_PROVIDER=fake`。配了 `dashscope` 却缺 `OCR_API_KEY` / `OCR_BASE_URL` 会**启动失败**，不会静默退回演示数据——后者会让人误以为真实识别已经接通。key 写进日志前会被遮成 `***`。

> **凭据归属。** 仓库里不含任何凭据，`.env` 不进版本库。下面这组准确率是在**作者的个人测试账号**上跑出来的，那个账号只用于开发期验证。部署方需要使用自己的百炼账号，把 key 填进服务器上的 `.env`；识别调用产生的费用由该账号承担。

### 这套模型是怎么选出来的（实测摘要）

| 模型 | 印刷件字段准确率 | 结论 |
|---|---|---|
| `qwen3.5-ocr` | 96.6%（人工修正率 3.4%，行匹配 100%） | 主模型 |
| `qwen3-vl-plus` | 92.0% | 第二意见，用于交叉裁决 |
| `qwen-vl-ocr` | 48.9% | 落选。也是唯一一个会把空表格行格「填满」的模型 |
| `vanchin/deepseek-ocr` | 未测出 | 78 次调用全部返回「产品未开通」，需先在控制台开通该产品 |

- **样本**：74 张真实扫描件 + 4 张小票，逐字段与人工标注比对。评测脚本是 `backend/tools/eval_adapter.py`。
- **耗时**：单页实测 5—7 秒，最慢 19.6 秒。`OCR_TIMEOUT_SECONDS=240` 是给多页与网络抖动留的余量。
- 落选的两个型号写死在 `src/config.py` 的 `REJECTED_OCR_MODELS` 里，配进 `OCR_MODELS` 会直接拒绝启动——避免「配了却更差，而没人发现」。
- ⚠️ **这组数字只对「这份模型名单 + 这版提示词」成立。** 提示词的 sha256 前 12 位被当作被测配置的身份证记在代码里（`CONTENT_PROMPT_SHA12 = "67fb7df1217b"`、`PURCHASE_DOC_PROMPT_SHA12 = "bfdb11980b6f"`）。模型、提示词、服务商三者任意一个动了，上表即作废，必须重跑 `tools/eval_adapter.py` 才有新结论。
- 原始评测记录在 `backend/docs/impl_record.md`，其中含真实客户单据信息，**不随仓库交付**。

### 要换成别的识别服务，哪些地方要改

**必改：**

1. **新建 `backend/src/integrations/<新厂商>.py`** — 照 `dashscope.py` 的结构写：请求构造、提示词及其 SHA 常量、响应解析、错误分类与重试策略。
2. **`backend/src/integrations/ocr.py` 的 `build_recognizer()`** — 加一个分支，把新实现挂上去。`Recognizer` 协议和 `src/contracts.py` 里的结果类型不要动：业务层只认这两样，不认识任何厂商。
3. **`backend/src/config.py`** — 三处：`IMPLEMENTED_OCR_PROVIDERS` 注册新厂商名；`DEFAULT_OCR_MODELS` 与 `REJECTED_OCR_MODELS` 换成新厂商的型号名单；凭据校验里 `if ocr_provider == OCR_PROVIDER_DASHSCOPE` 那一段要覆盖新厂商，否则缺 key 时不会在启动阶段就报错。
4. **`backend/.env.example` 和服务器上的 `.env`** — `OCR_PROVIDER`、`OCR_MODELS`、`OCR_API_KEY`、`OCR_BASE_URL`。

**按情况改：**

5. **`backend/src/integrations/crosscheck.py`** — 只有新厂商也要跑多模型交叉裁决时才动。`OCR_MODELS` 里只配一个型号时走单模型路径，不经过它。
6. **测试**：`backend/tests/` 下的 `test_config.py`、`test_ocr_adapter.py`、`test_extraction_service.py`、`test_intake_recognition.py`、`test_layering.py`、`test_worker.py` 盯着厂商名单与适配器行为。

**换完必做：**

7. **重跑 `backend/tools/eval_adapter.py`**，用自己的样本重新测一遍准确率。上面那张表是 qwen 那两个模型的成绩；提示词、格线检测与格子裁剪的参数、交叉裁决的规则都是围绕它们调出来的，换了服务商就不再适用。

新服务商如果同样走 OpenAI 兼容的 `/chat/completions`，第 1 步可以从 `dashscope.py` 改起而不是从零写；协议不兼容的（例如 Google Vision、Azure Document Intelligence 那类专有接口）则需整份重写。

## 4. 构建前端

```bash
cd /srv/inventory/frontend
npm ci
npm run typecheck
npm run build:h5
test -f dist/build/h5/index.html
```

Nginx 稍后直接读取 `frontend/dist/build/h5/`。`vite.config.ts` 的 5173 端口及 `/api` 开发代理只用于本地开发；线上由 Nginx 在同一域名下提供页面并转发 `/api/`、`/health`，前端不用改成跨域请求。

## 5. 用 systemd 运行后端

创建 `/etc/systemd/system/inventory.service`，将 `YOUR_USER`、`YOUR_GROUP` 替换为拥有 `/srv/inventory` 的 Linux 用户及其主用户组（可用 `id -un`、`id -gn` 查看）：

```ini
[Unit]
Description=Inventory Flask API and OCR worker
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=YOUR_USER
Group=YOUR_GROUP
WorkingDirectory=/srv/inventory/backend
Environment=PYTHONUNBUFFERED=1
ExecStart=/srv/inventory/backend/.venv/bin/gunicorn --workers 1 --threads 4 --timeout 120 --bind 127.0.0.1:5000 --access-logfile - --error-logfile - app:app
Restart=on-failure
RestartSec=5
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
```

`app.py` 在 Gunicorn 导入时读取 `.env`；真实 OCR 且 `OCR_WORKER_MODE=thread` 时，还会在**同一进程**启动识别线程。当前 SQLite 任务领取锁只在进程内有效，因此这里固定 **一个 Gunicorn worker**、不加 `--preload`，也不另起 `python -m src.worker`。增加 worker 进程或独立 worker 前，必须先改造跨进程任务领取逻辑，否则可能重复识别同一页并重复计费。线程数 `--threads 4` 仅用于处理 HTTP 请求，与 `OCR_WORKER_THREADS` 不同。

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now inventory
sudo systemctl status inventory --no-pager
curl -f http://127.0.0.1:5000/health
```

如启动失败，先看 `journalctl -u inventory -n 100 --no-pager`，再核对 `.env`、虚拟环境、数据库目录权限。5000 端口只绑定回环地址，不在云服务器安全组或防火墙中开放。

## 6. Nginx、HTTPS 与访问限制

为域名设置 DNS A/AAAA 记录，云安全组只开放 SSH、80、443。先创建仅供证书验证的站点；此时**不要上传真实单据**。将以下配置写入 `/etc/nginx/sites-available/inventory`，替换域名：

```nginx
server {
    listen 80;
    server_name inventory.example.com;
    location ^~ /.well-known/acme-challenge/ {
        root /var/www/certbot;
    }
    location / { return 503; }
}
```

```bash
sudo mkdir -p /var/www/certbot
sudo ln -s /etc/nginx/sites-available/inventory /etc/nginx/sites-enabled/inventory
sudo nginx -t
sudo systemctl reload nginx
```

按 [Certbot 的 Nginx/Linux 指南](https://certbot.eff.org/instructions?os=snap&ws=nginx)安装 Certbot，然后用 Webroot 取得证书并验证续期：

```bash
sudo certbot certonly --webroot -w /var/www/certbot -d inventory.example.com
sudo certbot renew --dry-run
```

创建演示账号；命令会交互式询问密码，不要把密码写在命令行里。以后增加账号时省略 `-c`，否则会覆盖原文件。[Nginx Basic Auth 文档](https://nginx.org/en/docs/http/ngx_http_auth_basic_module.html)

```bash
sudo htpasswd -c /etc/nginx/inventory.htpasswd mentor
sudo chown root:www-data /etc/nginx/inventory.htpasswd
sudo chmod 640 /etc/nginx/inventory.htpasswd
```

把 `/etc/nginx/sites-available/inventory` 改为最终配置：

```nginx
server {
    listen 80;
    server_name inventory.example.com;
    location ^~ /.well-known/acme-challenge/ {
        root /var/www/certbot;
    }
    location / { return 301 https://$host$request_uri; }
}

server {
    listen 443 ssl;
    server_name inventory.example.com;
    ssl_certificate /etc/letsencrypt/live/inventory.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/inventory.example.com/privkey.pem;

    auth_basic "Inventory demo";
    auth_basic_user_file /etc/nginx/inventory.htpasswd;

    root /srv/inventory/frontend/dist/build/h5;
    index index.html;
    client_max_body_size 80m;

    location /api/ {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }

    location = /health {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host $host;
    }

    location / {
        try_files $uri $uri/ /index.html;
    }
}
```

`proxy_pass` 后不带 `/`，这样 `/api/...` 会原样传给 Flask。[Nginx 反向代理文档](https://nginx.org/en/docs/http/ngx_http_proxy_module.html) 默认请求体限制仅 1 MB，这里提高到 80 MB；Flask 仍按 `UPLOAD_MAX_BYTES` 校验单文件大小。[Nginx 请求体限制](https://nginx.org/en/docs/http/ngx_http_core_module.html)

```bash
sudo nginx -t
sudo systemctl reload nginx
curl -I https://inventory.example.com/
curl -u mentor https://inventory.example.com/health
```

第一条访问应要求登录（401），第二条输入密码后应返回 `{"status":"ok", ...}`。浏览器再检查首页、单据库、上传后进入审核页、食材页价格标签。若看到 413，核对 Nginx 与后端上传限制；若看到 502，检查 `inventory.service`。证书和访问控制生效后再上传真实原件。

## 7. 更新与备份

数据库、上传原件都在 `backend/var/`，更新前先停止服务并整体备份该目录。备份文件也要限制访问，不要提交到 GitHub。

```bash
sudo systemctl stop inventory
sudo install -d -m 700 -o "$USER" -g "$(id -gn)" /srv/inventory-backups
tar -czf "/srv/inventory-backups/inventory-$(date +%F-%H%M).tgz" -C /srv/inventory/backend var

cd /srv/inventory
git pull --ff-only
cd backend
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m alembic upgrade head
cd ../frontend
npm ci
npm run build:h5
sudo systemctl start inventory
```

若部署依赖发生变化，也要更新 Gunicorn 等单独安装的运行依赖。更新后检查 `systemctl status inventory`、`journalctl -u inventory -n 100 --no-pager`、`/health` 和实际页面。恢复时须先停服务，再把同一次备份中的 SQLite 数据库和上传原件**一起**恢复，之后启动服务。

## 当前限制

- 这是单机 SQLite 方案：不要用多个 Gunicorn 进程、多个应用实例或独立识别进程并行抢同一任务。需要横向扩容时先修改任务领取与数据库方案。
- Basic Auth 保护的是整个演示站点，不提供应用内用户、角色、审计与数据隔离。多人共用时会看到同一批单据。
- `OCR_PROVIDER=fake` 只供演示。真实识别会调用外部服务并产生费用，费用由所配账号承担；上传原件的数据使用范围需事先确认。当前配置与更换办法见第 3 节。
- 服务器上的 `backend/.env`、`backend/var/` 不在 Git 仓库里。仅 clone 源码的一方需要自行配置并迁移数据库。

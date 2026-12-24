# 监控服务器搭建教程（Prometheus + Grafana）

本教程教你从零搭一台监控机，监控另一台业务服务器上的网站。内容来自 2026-11-25 的真实部署，每一步都在 Ubuntu 26.04 上执行并验证过。

**范围**：采集与可视化（Prometheus、blackbox_exporter、node_exporter、Grafana、HTTPS）。**告警与钉钉通知不在本教程内**，见文末“没有涵盖的内容”。

> 文中的地址都是占位符，请替换成你自己的：
>
> | 占位符 | 含义 |
> | --- | --- |
> | `MONITOR_IP` | 监控机的公网 IP |
> | `TARGET_IP` | 被监控的业务服务器公网 IP |
> | `monitor.example.com` | 指向监控机的域名，用来打开 Grafana |
> | `site.example.com` | 被监控的网站域名 |
>
> 不要把密码写进文档或脚本，也不要提交到 Git。

## 1. 先理解整体结构

Prometheus 采用“拉取”模式：它按固定间隔（本教程 30 秒）去各个采集器的 `/metrics` 地址取数据，存进自己的时序数据库；Grafana 只负责从 Prometheus 查询并画图。

```text
业务服务器 TARGET_IP                               监控机 MONITOR_IP
  node_exporter   :9100  ──┐                        Prometheus 127.0.0.1:9090
  mysqld_exporter :9104  ──┼── 只允许监控机访问 ──▶   blackbox_exporter 127.0.0.1:9115 ──探测──▶ https://site.example.com
  nginx-exporter  :9113  ──┘                        node_exporter 127.0.0.1:9100（监控机自己）
                                                    Grafana 127.0.0.1:3000 ◀── Nginx(443, HTTPS) ◀── 浏览器
```

各组件的作用：

| 组件 | 装在哪 | 作用 |
| --- | --- | --- |
| Prometheus | 监控机 | 定时抓取并存储指标 |
| blackbox_exporter | 监控机 | **从外部**探测网站：能不能打开、返回内容对不对、HTTPS 证书还剩几天 |
| node_exporter | 两台都装 | 主机指标：CPU、内存、磁盘、负载、网络、systemd 服务是否运行 |
| mysqld_exporter | 业务服务器 | MySQL 是否存活、连接数、查询量 |
| nginx-exporter | 业务服务器 | Nginx 连接数与请求量 |
| Grafana | 监控机 | 面板与图表 |

两个设计原则贯穿全文：

- **采集端口不对公网开放。** 这些端口没有认证，任何人能连上就能看到你服务器的详细信息。
- **站点探测要从监控机经公网发起**，这样走的是真实用户的路径（DNS、证书、Nginx、应用都被覆盖），比在业务服务器本机探测更能发现问题。

## 2. 准备工作

**服务器要求**：监控机建议至少 2 GB 内存。实测各组件内存占用约为：Grafana 300 MB、Prometheus 55 MB（数据量小时），其余合计几十 MB。系统 Ubuntu 22.04 及以上都可以，以下命令以 Ubuntu 26.04 为准。

**需要提前准备的事项**：

1. 两台服务器都能 SSH 登录，并且账号有 `sudo` 权限。
2. `monitor.example.com` 已解析到 `MONITOR_IP`（A 记录）。检查：`getent hosts monitor.example.com`。
3. 云厂商安全组：
   - 监控机放行 22、80、443。
   - 业务服务器放行 `9100`、`9104`、`9113` 端口，**来源只填 `MONITOR_IP/32`**。如果安全组里这些端口对 `0.0.0.0/0` 开放，第 5.5 节的 systemd 限制会作为第二层保护。
4. 复用旧服务器时，先确认上面没有你还需要的服务和数据，再下线（见第 3 节）。

## 3. （可选）下线监控机上原有的服务

如果监控机是一台旧服务器，先释放内存。以下是停用但不删除数据的做法，之后可以随时恢复：

```bash
sudo systemctl disable --now 旧服务名 mysql
sudo rm -f /etc/nginx/sites-enabled/旧站点
sudo nginx -t && sudo systemctl reload nginx
free -m
```

**不要先删数据。** 先停用、观察几天确认没有问题，再自己决定是否清理。

## 4. 监控机：安装 Prometheus 与采集器

### 4.1 用 apt 安装

Ubuntu 仓库里都有这些组件，直接装，好处是自带 systemd 服务和后续的安全更新：

```bash
sudo apt-get update
sudo apt-get install -y prometheus prometheus-blackbox-exporter prometheus-node-exporter nginx certbot python3-certbot-nginx fail2ban
```

> 装 `prometheus` 时会连带安装 `prometheus-alertmanager`。本教程不用它，但它默认也监听 `*:9093` 和 `*:9094`（所有网卡），**必须处理**，二选一：不用就停掉并禁用 `sudo systemctl disable --now prometheus-alertmanager`；以后要做告警就把 `/etc/default/prometheus-alertmanager` 的 `ARGS` 设为 `--web.listen-address=127.0.0.1:9093 --cluster.listen-address=`（后半截关闭集群端口 9094）。

### 4.2 把所有端口收紧到只监听本机

**这是最容易漏的一步。** apt 装好后这些服务默认监听 `*`（所有网卡），也就是公网可达。检查：

```bash
sudo ss -ltnp | grep -E ":9[0-9]{3} "
```

看到 `*:9090`、`*:9100` 之类就是没收紧。它们的启动参数在 `/etc/default/` 下的文件里，改成：

```bash
echo 'ARGS="--web.listen-address=127.0.0.1:9090 --storage.tsdb.retention.time=30d"' | sudo tee /etc/default/prometheus
echo 'ARGS="--config.file /etc/prometheus/blackbox.yml --web.listen-address=127.0.0.1:9115"' | sudo tee /etc/default/prometheus-blackbox-exporter
echo 'ARGS="--web.listen-address=127.0.0.1:9100 --collector.systemd --collector.systemd.unit-include=(prometheus.*|grafana-server|nginx|certbot)\.(service|timer)"' | sudo tee /etc/default/prometheus-node-exporter
sudo systemctl restart prometheus prometheus-blackbox-exporter prometheus-node-exporter
```

参数说明：

- `--storage.tsdb.retention.time=30d`：数据保留 30 天，到期自动删除，避免磁盘越用越满。
- `--collector.systemd`：让 node_exporter 额外导出 systemd 服务状态，后面“服务是否在运行”靠它。`unit-include` 只导出你关心的服务，指标更少、更干净。

验证，应当只看到 `127.0.0.1`：

```bash
sudo ss -ltnp | grep -E ":9[0-9]{3} " | awk '{print $4}'
curl -s 127.0.0.1:9090/-/ready        # 应输出 Prometheus Server is Ready.
```

### 4.3 配置站点探测（blackbox）

blackbox 用“模块”描述怎么探测。编辑 `/etc/prometheus/blackbox.yml`（先备份：`sudo cp blackbox.yml blackbox.yml.orig`），内容换成：

```yaml
modules:
  http_2xx:                 # 通用：能打开并返回 2xx
    prober: http
    timeout: 10s
    http:
      preferred_ip_protocol: ip4
      follow_redirects: true
  http_health:              # 健康检查：必须返回 200，且内容含 "status":"ok"
    prober: http
    timeout: 10s
    http:
      preferred_ip_protocol: ip4
      valid_status_codes: [200]
      fail_if_body_not_matches_regexp: ['"status"\s*:\s*"ok"']
  http_redirect:            # HTTP 应 301 跳转到 HTTPS
    prober: http
    timeout: 10s
    http:
      preferred_ip_protocol: ip4
      follow_redirects: false
      valid_status_codes: [301]
```

`http_health` 里的内容校验取决于你的应用返回什么。本教程假设 `/healthz` 返回 `{"status":"ok"}`，请按你的应用调整，或者去掉 `fail_if_body_not_matches_regexp` 那一行。

### 4.4 写 Prometheus 抓取配置

编辑 `/etc/prometheus/prometheus.yml`（同样先备份），内容换成：

```yaml
global:
  scrape_interval: 30s
  evaluation_interval: 30s
  external_labels:
    monitor: 'monitor.example.com'

scrape_configs:
  - job_name: prometheus
    static_configs:
      - targets: ['127.0.0.1:9090']
  - job_name: blackbox-exporter
    static_configs:
      - targets: ['127.0.0.1:9115']

  # 主机指标：监控机自己 + 业务服务器
  - job_name: node
    static_configs:
      - targets: ['127.0.0.1:9100']
        labels: {host: monitor}
      - targets: ['TARGET_IP:9100']
        labels: {host: site}
  - job_name: mysql-site
    static_configs:
      - targets: ['TARGET_IP:9104']
        labels: {host: site}
  - job_name: nginx-site
    static_configs:
      - targets: ['TARGET_IP:9113']
        labels: {host: site}

  # 外部探测：每个 job 用一个 blackbox 模块
  - job_name: blackbox-site-health
    metrics_path: /probe
    params: {module: [http_health]}
    static_configs:
      - targets: ['https://site.example.com/healthz']
    relabel_configs: &bb
      - source_labels: [__address__]
        target_label: __param_target
      - source_labels: [__param_target]
        target_label: instance
      - target_label: __address__
        replacement: 127.0.0.1:9115
  - job_name: blackbox-site-home
    metrics_path: /probe
    params: {module: [http_2xx]}
    static_configs:
      - targets: ['https://site.example.com/']
    relabel_configs: *bb
  - job_name: blackbox-site-redirect
    metrics_path: /probe
    params: {module: [http_redirect]}
    static_configs:
      - targets: ['http://site.example.com/']
    relabel_configs: *bb
```

**读懂 `relabel_configs`**：这段是 blackbox 的固定写法。Prometheus 不直接访问网站，而是访问 blackbox（`127.0.0.1:9115/probe`），把真正要探测的网址作为参数 `target` 传过去。三步分别是：把原来的地址存为 `target` 参数、把它同时作为 `instance` 标签（图表上显示网址）、把抓取地址改成 blackbox。`&bb` 和 `*bb` 是 YAML 的“定义/引用”，让三个 job 共用同一段。

检查语法并重载：

```bash
promtool check config /etc/prometheus/prometheus.yml
sudo systemctl restart prometheus
```

**此时业务服务器的采集器还没装，`TARGET_IP` 的三个目标会显示 DOWN，这是正常的**，下一节装完就会变绿。

## 5. 业务服务器：安装采集器

### 5.1 安装

```bash
sudo apt-get install -y prometheus-node-exporter prometheus-mysqld-exporter prometheus-nginx-exporter
```

### 5.2 Nginx 状态页（仅本机可访问）

nginx-exporter 通过 Nginx 的 `stub_status` 页面取数据。让它只监听 127.0.0.1 的一个独立端口，外部访问不到：

```bash
sudo tee /etc/nginx/conf.d/stub-status.conf >/dev/null <<'EOF'
server {
    listen 127.0.0.1:8080;
    server_name _;
    access_log off;
    location = /stub_status { stub_status; allow 127.0.0.1; deny all; }
}
EOF
sudo nginx -t && sudo systemctl reload nginx
curl -s 127.0.0.1:8080/stub_status        # 应输出 Active connections: ...
```

### 5.3 为 MySQL 建一个最小权限的采集账号

**不要用应用的账号，更不要用 root。** 采集账号只需要读状态，并限制最多 3 个连接：

```bash
PW=$(openssl rand -hex 16)               # 随机密码，不会显示在屏幕上
sudo mysql <<SQL
CREATE USER IF NOT EXISTS 'prom_exporter'@'127.0.0.1' IDENTIFIED BY '$PW' WITH MAX_USER_CONNECTIONS 3;
GRANT PROCESS, REPLICATION CLIENT ON *.* TO 'prom_exporter'@'127.0.0.1';
GRANT SELECT ON performance_schema.* TO 'prom_exporter'@'127.0.0.1';
SQL
sudo mkdir -p /etc/prometheus             # 这个目录在业务服务器上默认不存在，必须先建
printf '[client]\nuser=prom_exporter\npassword=%s\nhost=127.0.0.1\nport=3306\n' "$PW" | sudo tee /etc/prometheus/mysqld.cnf >/dev/null
sudo chown prometheus:prometheus /etc/prometheus/mysqld.cnf
sudo chmod 600 /etc/prometheus/mysqld.cnf
unset PW
```

密码只存在这个 600 权限的文件里。注意 `mkdir -p /etc/prometheus` 这一行：我第一次部署时漏了它，结果 `tee` 报 “No such file or directory”，exporter 起来了但连不上 MySQL。

### 5.4 设置启动参数

```bash
echo 'ARGS="--web.listen-address=:9100 --collector.systemd --collector.systemd.unit-include=(你的应用服务名.*|nginx|mysql|ssh|certbot)\.(service|timer)"' | sudo tee /etc/default/prometheus-node-exporter
echo 'ARGS="--config.my-cnf=/etc/prometheus/mysqld.cnf --web.listen-address=:9104"' | sudo tee /etc/default/prometheus-mysqld-exporter
echo 'ARGS="--nginx.scrape-uri=http://127.0.0.1:8080/stub_status --web.listen-address=:9113"' | sudo tee /etc/default/prometheus-nginx-exporter
sudo chmod 600 /etc/default/prometheus-mysqld-exporter
```

这里的 `你的应用服务名` 要换成你实际的 systemd 服务名（`systemctl list-units --type=service` 可查）。监听用 `:端口` 而不是 `127.0.0.1`，因为监控机要从外面连进来，访问控制交给下一步。

### 5.5 用 systemd 限制只允许监控机访问（第二层保护）

安全组是第一层；这一步让每个采集器**自己**只接受来自本机和监控机的连接，即使安全组配错了也不会暴露：

```bash
for s in prometheus-node-exporter prometheus-mysqld-exporter prometheus-nginx-exporter; do
  sudo mkdir -p /etc/systemd/system/$s.service.d
  printf '[Service]\nIPAddressDeny=any\nIPAddressAllow=127.0.0.0/8 ::1 MONITOR_IP\n' | sudo tee /etc/systemd/system/$s.service.d/ipallow.conf >/dev/null
done
sudo systemctl daemon-reload
sudo systemctl enable --now prometheus-node-exporter prometheus-mysqld-exporter prometheus-nginx-exporter
sudo systemctl restart prometheus-node-exporter prometheus-mysqld-exporter prometheus-nginx-exporter
```

**注意**：如果以后监控机的 IP 变了，要同步修改这三个 `ipallow.conf`，然后 `daemon-reload` 并重启采集器，否则监控会失联。

### 5.6 验证采集器

先在业务服务器本机验证三个采集器都在工作：

```bash
systemctl is-active prometheus-node-exporter prometheus-mysqld-exporter prometheus-nginx-exporter
curl -s 127.0.0.1:9104/metrics | grep '^mysql_up '      # 应是 mysql_up 1
curl -s 127.0.0.1:9113/metrics | grep '^nginx_up '      # 应是 nginx_up 1
curl -s 127.0.0.1:9100/metrics | grep -E '^node_systemd_unit_state.*name="nginx.service",state="active"'   # 应是 ... 1
```

再验证访问控制：**从监控机**访问应该通，**从别处**（比如你自己的电脑）应该不通：

```bash
# 在监控机上执行，三个都应输出 200
for p in 9100 9104 9113; do curl -s -m 6 -o /dev/null -w "$p -> %{http_code}\n" http://TARGET_IP:$p/metrics; done
# 在其他机器上执行，应当超时或被拒绝
curl -s -m 6 -o /dev/null -w "%{http_code}\n" http://TARGET_IP:9100/metrics
```

## 6. 监控机：安装 Grafana

### 6.1 添加官方源并安装

Ubuntu 仓库里没有 Grafana，要用官方 apt 源：

```bash
sudo apt-get install -y gnupg
sudo mkdir -p /etc/apt/keyrings
curl -fsSL https://apt.grafana.com/gpg.key | sudo gpg --dearmor --yes -o /etc/apt/keyrings/grafana.gpg
echo "deb [signed-by=/etc/apt/keyrings/grafana.gpg] https://apt.grafana.com stable main" | sudo tee /etc/apt/sources.list.d/grafana.list
sudo apt-get update
sudo apt-get install -y grafana
dpkg -s grafana | grep ^Version
```

> 查看版本不要用 `grafana-server -v`：它已被弃用，会打印警告并返回非零退出码，写进 `set -e` 的脚本会让脚本半路退出。

### 6.2 配置：用环境变量，不要改 grafana.ini

Grafana 的每个配置项都可以用 `GF_段名_键名` 形式的环境变量覆盖，写在 `/etc/default/grafana-server` 里，比改 ini 文件更容易管理。**管理员密码用随机生成的**：

```bash
PW=$(openssl rand -base64 24 | tr -d '/+=' | cut -c1-20)
sudo tee -a /etc/default/grafana-server >/dev/null <<EOF
GF_SERVER_HTTP_ADDR=127.0.0.1
GF_SERVER_DOMAIN=monitor.example.com
GF_SERVER_ROOT_URL=https://monitor.example.com/
GF_SECURITY_ADMIN_USER=admin
GF_SECURITY_ADMIN_PASSWORD=$PW
GF_SECURITY_COOKIE_SECURE=true
GF_SECURITY_DISABLE_GRAVATAR=true
GF_USERS_ALLOW_SIGN_UP=false
GF_AUTH_ANONYMOUS_ENABLED=false
GF_ANALYTICS_REPORTING_ENABLED=false
GF_ANALYTICS_CHECK_FOR_UPDATES=false
GF_SNAPSHOTS_EXTERNAL_ENABLED=false
EOF
printf 'url=https://monitor.example.com\nusername=admin\npassword=%s\n' "$PW" | sudo tee /etc/grafana/admin-initial-password >/dev/null
sudo chmod 600 /etc/grafana/admin-initial-password
sudo chown root:grafana /etc/default/grafana-server && sudo chmod 640 /etc/default/grafana-server
unset PW
```

关键项：`HTTP_ADDR=127.0.0.1` 让 Grafana 只监听本机，只能通过 Nginx 访问；`ALLOW_SIGN_UP=false` 和 `ANONYMOUS_ENABLED=false` 关闭注册和匿名访问；`COOKIE_SECURE=true` 要求 Cookie 只走 HTTPS。

**注意**：`GF_SECURITY_ADMIN_PASSWORD` 只在 Grafana **第一次初始化数据库时**生效，之后你在界面里改了密码，这个环境变量不会再覆盖它。改过密码后建议把这一行删掉，避免旧密码留在服务器上。

### 6.3 预置数据源和面板目录

用“provisioning”让 Grafana 启动时自动加载数据源和面板，省得手工点：

```bash
sudo mkdir -p /etc/grafana/provisioning/datasources /etc/grafana/provisioning/dashboards /var/lib/grafana/dashboards

sudo tee /etc/grafana/provisioning/datasources/prometheus.yaml >/dev/null <<'EOF'
apiVersion: 1
datasources:
  - name: Prometheus
    type: prometheus
    uid: prometheus
    access: proxy
    url: http://127.0.0.1:9090
    isDefault: true
    editable: false
EOF

sudo tee /etc/grafana/provisioning/dashboards/dashboards.yaml >/dev/null <<'EOF'
apiVersion: 1
providers:
  - name: default
    folder: 监控
    type: file
    allowUiUpdates: true
    options:
      path: /var/lib/grafana/dashboards
EOF
```

数据源指定了固定的 `uid: prometheus`，后面的面板 JSON 里就可以用这个 uid 引用，不会因为重装而失效。

### 6.4 导入现成的社区面板

不需要自己从零画图。grafana.com 上有大量成熟面板，用 ID 下载即可。下面三个都验证过：

| ID | 名称 | 用途 |
| --- | --- | --- |
| 1860 | Node Exporter Full | 主机指标，最全 |
| 7362 | MySQL Overview | MySQL 状态 |
| 13659 | Blackbox Exporter (HTTP prober) | 站点探测与证书 |

社区面板的 JSON 里常有 `${DS_PROMETHEUS}` 这样的数据源占位符，直接用会报“数据源找不到”，需要替换成我们固定的 uid：

```bash
dl() { id=$1; name=$2
  curl -fsSL -m 40 "https://grafana.com/api/dashboards/$id/revisions/latest/download" -o /tmp/$name.raw &&
  sed -E 's/\$\{DS_[A-Za-z0-9_-]+\}/prometheus/g' /tmp/$name.raw | sudo tee /var/lib/grafana/dashboards/$name.json >/dev/null &&
  echo "ok $name"; }
dl 1860  node-exporter-full
dl 7362  mysql-overview
dl 13659 blackbox-http
sudo chown -R grafana:grafana /var/lib/grafana/dashboards
grep -c '\${DS_' /var/lib/grafana/dashboards/*.json      # 每个文件都应是 0
```

### 6.5 自己做一个总览面板（可选）

社区面板很全但信息太散。可以在 Grafana 界面里新建一个面板，把最关心的几项放在一起。以下是常用的查询（PromQL），粘贴到面板的 Query 里即可：

| 面板 | 查询 | 说明 |
| --- | --- | --- |
| 站点健康（状态） | `probe_success{job="blackbox-site-health"}` | 1 正常，0 故障 |
| 证书剩余天数 | `(probe_ssl_earliest_cert_expiry{job="blackbox-site-health"} - time()) / 86400` | 建议阈值：<14 橙、<5 红 |
| 探测耗时（秒） | `probe_duration_seconds{job="blackbox-site-health"}` | 反映站点响应速度 |
| 应用服务是否运行 | `node_systemd_unit_state{host="site",name="你的服务.service",state="active"}` | 1 运行，0 停止 |
| MySQL | `mysql_up` | 1 正常 |
| Nginx | `nginx_up` | 1 正常 |
| CPU 使用率（%） | `100 - avg(rate(node_cpu_seconds_total{host="site",mode="idle"}[5m])) * 100` | |
| 内存使用率（%） | `(1 - node_memory_MemAvailable_bytes{host="site"} / node_memory_MemTotal_bytes{host="site"}) * 100` | 用 MemAvailable，不是 MemFree |
| 根分区使用率（%） | `100 - node_filesystem_avail_bytes{host="site",mountpoint="/",fstype=~"ext4\|xfs"} / node_filesystem_size_bytes{host="site",mountpoint="/",fstype=~"ext4\|xfs"} * 100` | |
| 5 分钟负载 | `node_load5{host="site"}` | 与 CPU 核数对比 |

做好后在面板页点 “Save dashboard”。要备份，进入面板设置 → JSON Model 复制保存即可。

### 6.6 启动 Grafana（第一次要多等一会儿）

```bash
sudo systemctl enable --now grafana-server
sleep 30
systemctl is-active grafana-server
curl -s 127.0.0.1:3000/api/health          # 应输出 "database": "ok"
```

**第一次启动要等 20～30 秒才会监听 3000 端口**，因为它要初始化数据库并自动安装几个内置插件。我部署时在这里差点以为启动失败了，其实只是还没好，看日志（`sudo journalctl -u grafana-server -n 20`）能看到它在安装插件。

## 7. 用 Nginx 提供 HTTPS 访问

### 7.1 先做一个只有 80 端口的站点，用来申请证书

Let's Encrypt 需要在 80 端口验证域名归属，所以先放一个最简站点：

```bash
sudo mkdir -p /var/www/certbot
sudo tee /etc/nginx/sites-available/monitor >/dev/null <<'EOF'
server {
    listen 80;
    listen [::]:80;
    server_name monitor.example.com;
    location /.well-known/acme-challenge/ { root /var/www/certbot; }
    location / { return 301 https://$host$request_uri; }
}
EOF
sudo ln -sf /etc/nginx/sites-available/monitor /etc/nginx/sites-enabled/monitor
sudo nginx -t && sudo systemctl reload nginx
```

### 7.2 申请证书并设置自动续期后重载

```bash
sudo certbot certonly --webroot -w /var/www/certbot -d monitor.example.com \
  --non-interactive --agree-tos --register-unsafely-without-email
sudo mkdir -p /etc/letsencrypt/renewal-hooks/deploy
printf '#!/bin/sh\nsystemctl reload nginx\n' | sudo tee /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh >/dev/null
sudo chmod 755 /etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh
sudo certbot renew --dry-run               # 模拟续期，应显示 success
systemctl list-timers certbot.timer --no-pager
```

> `--register-unsafely-without-email` 表示不留邮箱。证书到期前续期失败时，你**不会**收到邮件。想收邮件，把它换成 `--email 你的邮箱`。

### 7.3 写正式的 HTTPS 站点

```bash
sudo tee /etc/nginx/grafana-proxy.conf >/dev/null <<'EOF'
proxy_pass http://127.0.0.1:3000;
proxy_set_header Host              $http_host;
proxy_set_header X-Real-IP         $remote_addr;
proxy_set_header X-Forwarded-For   $remote_addr;
proxy_set_header X-Forwarded-Proto $scheme;
EOF

sudo tee /etc/nginx/sites-available/monitor >/dev/null <<'EOF'
limit_req_zone $binary_remote_addr zone=graf_login:10m rate=10r/m;

server {
    listen 80;
    listen [::]:80;
    server_name monitor.example.com;
    location /.well-known/acme-challenge/ { root /var/www/certbot; }
    location / { return 301 https://$host$request_uri; }
}

# 其他域名或直接用 IP 访问：不响应
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    listen 443 ssl default_server;
    listen [::]:443 ssl default_server;
    server_name _;
    ssl_certificate     /etc/letsencrypt/live/monitor.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/monitor.example.com/privkey.pem;
    return 444;
}

server {
    listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;
    server_name monitor.example.com;
    ssl_certificate     /etc/letsencrypt/live/monitor.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/monitor.example.com/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_timeout 1d;
    ssl_session_cache shared:SSL:10m;
    server_tokens off;
    add_header Strict-Transport-Security "max-age=31536000" always;
    add_header X-Content-Type-Options nosniff always;

    location = /login {                       # 登录接口限速，防暴力破解
        limit_req zone=graf_login burst=10 nodelay;
        include /etc/nginx/grafana-proxy.conf;
    }
    location /api/live/ {                     # Grafana 实时推送用 WebSocket
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        include /etc/nginx/grafana-proxy.conf;
    }
    location / {
        include /etc/nginx/grafana-proxy.conf;
    }
}
EOF
sudo nginx -t && sudo systemctl reload nginx
```

`http2 on;` 单独一行的写法适用于 Nginx 1.25.1 及以上（Ubuntu 26.04 自带 1.28）。如果你的 Nginx 更旧，把 `listen 443 ssl;` 改成 `listen 443 ssl http2;` 并删掉 `http2 on;`。

## 8. 加固监控机的 SSH

监控机的 22 端口开在公网上，会被持续扫描和暴力破解。`fail2ban` 在 4.1 节已经装好，默认启用 `sshd` 规则，连续失败会自动封 IP：

```bash
sudo fail2ban-client status sshd
```

我部署时就看到已有 2 个攻击 IP 被封。更根本的做法是**改用密钥登录并关闭密码登录**，同时在安全组里把 22 端口限制为你自己的固定 IP。

## 9. 整体验证清单

全部做完后，逐项检查。**从监控机上**执行：

```bash
# 1) 所有抓取目标都应是 up
curl -s 127.0.0.1:9090/api/v1/targets | python3 -c "
import json,sys
for t in sorted(json.load(sys.stdin)['data']['activeTargets'], key=lambda x: x['labels']['job']):
    print(f\"{t['labels']['job']:24} {t['health']:5} {t['lastError'][:50]}\")"

# 2) 站点探测应为 1，证书剩余天数合理
curl -s 127.0.0.1:9090/api/v1/query --data-urlencode 'query=probe_success' | python3 -m json.tool | grep -E '"instance"|"1"'

# 3) Grafana 数据源可用（用初始密码）
. <(sudo cat /etc/grafana/admin-initial-password)
curl -s -u admin:$password http://127.0.0.1:3000/api/datasources/uid/prometheus/health
```

**从你自己的电脑上**检查对外暴露面，应该只有 80、443 能通：

```bash
curl -sI http://monitor.example.com/ | head -2           # 应是 301 跳转 https
curl -sI https://monitor.example.com/login | head -1     # 应是 200
curl -s -o /dev/null -w "%{http_code}\n" https://monitor.example.com/api/search   # 匿名访问，应是 401
for p in 9090 9100 9115 3000; do curl -s -m 5 -o /dev/null -w "$p -> %{http_code}\n" http://MONITOR_IP:$p/ || echo "$p 不通（预期）"; done
curl -sk -m 8 https://MONITOR_IP/ -o /dev/null -w "%{http_code}\n" || echo "用 IP 访问被断开（预期）"
```

最后用浏览器打开 `https://monitor.example.com`，用 `admin` 登录，在“监控”文件夹里看面板。**面板刚建好时曲线是空的**，要等几分钟积累数据。

## 10. 常见问题

| 现象 | 原因与处理 |
| --- | --- |
| 目标显示 DOWN，错误是 `context deadline exceeded` 或 `connection refused` | 先在业务服务器本机 `curl 127.0.0.1:9100/metrics`；再检查云安全组是否放行了对应端口给监控机；再检查 `ipallow.conf` 里的监控机 IP 是否写对 |
| `mysql_up` 为 0 | 看 `sudo journalctl -u prometheus-mysqld-exporter -n 20`；常见原因是 `/etc/prometheus/mysqld.cnf` 不存在或权限不对（要属于 `prometheus` 用户、权限 600），或 MySQL 账号密码不对 |
| `nginx_up` 为 0 | `curl 127.0.0.1:8080/stub_status` 是否有输出；检查 exporter 的 `--nginx.scrape-uri` |
| `probe_success` 为 0 | 在监控机上手动 `curl -sv https://site.example.com/healthz`，看是 DNS、证书、状态码还是内容不匹配（`http_health` 要求内容含 `"status":"ok"`） |
| Grafana 面板提示数据源找不到 | 社区面板里还有 `${DS_...}` 占位符，重新执行 6.4 节的 `sed` 替换，再 `sudo systemctl restart grafana-server` |
| Grafana 刚装完打不开 | 第一次启动要等 20～30 秒，见 6.6 节 |
| 改了 `/etc/default/grafana-server` 不生效 | 需要 `sudo systemctl restart grafana-server`；管理员密码只在第一次初始化时生效 |
| 登录 Grafana 提示密码错误 | 用 `sudo grafana cli --homepath /usr/share/grafana admin reset-admin-password '新密码'` 重置 |
| 面板里图表是空的 | 刚部署要等几分钟；确认时间范围（右上角）；确认 Prometheus 里该指标存在：在监控机上执行 `curl -s '127.0.0.1:9090/api/v1/query?query=up'` |
| 改了 `prometheus.yml` 想生效 | 先 `promtool check config` 校验，再 `sudo systemctl restart prometheus` |
| 在脚本里装完软件后脚本中途退出 | 如果用了 `set -e`，命令返回非零（比如 `grafana-server -v`）就会退出，换成能正常返回 0 的命令 |
| 某台服务器上超长命令或超大数据包导致 SSH 断开 | 偶发于个别网络环境（我遇到过单条命令超过约 1.2 KB 就被重置）。把脚本拆成小段上传，或用 `scp` 传文件再执行 |

## 11. 日常维护

```bash
# 看服务状态
systemctl status prometheus grafana-server prometheus-blackbox-exporter nginx --no-pager
# 看 Prometheus 数据占用的磁盘
sudo du -sh /var/lib/prometheus
# 看 Grafana 日志
sudo journalctl -u grafana-server -n 50 --no-pager
# 看证书到期时间
sudo certbot certificates
# 改完配置后校验
promtool check config /etc/prometheus/prometheus.yml
sudo nginx -t
```

**要备份的内容**（都很小）：`/etc/prometheus/`、`/etc/grafana/`、`/var/lib/grafana/`（含你手工做的面板和用户）、`/etc/default/` 下三个文件、`/etc/nginx/sites-available/monitor` 和 `/etc/nginx/grafana-proxy.conf`。Prometheus 的历史数据（`/var/lib/prometheus`）丢了只是丢曲线，重装后会重新开始积累，一般不必备份。

**新增一台被监控服务器**：在新机器上做第 5 节（采集器）；在监控机的 `prometheus.yml` 里给 `node` 这个 job 加一行 `- targets: ['新机器IP:9100']` 并加上 `labels: {host: 名字}`；重启 Prometheus。新机器的安全组和 `ipallow.conf` 里放行监控机 IP。

**升级**：`sudo apt-get update && sudo apt-get upgrade` 会带上这些组件的更新。升级 Grafana 前建议先备份 `/var/lib/grafana/`。

## 12. 资源占用参考

部署完成后的监控机（2 核 / 1.9 GB 内存 / 另有 2 GB swap），已用内存约 850 MB，其中 Grafana 约 300 MB、Prometheus 约 55 MB。业务服务器上三个采集器合计几十 MB，对网站几乎没有影响。

如果监控机内存紧张，可以关闭 Grafana 的后台自动安装插件：在 `/etc/default/grafana-server` 加一行 `GF_PLUGINS_PREINSTALL_DISABLED=true`，然后重启 Grafana。

## 13. 没有涵盖的内容

本教程只做到“看得见”，没有做到“出事了会通知你”。下面这些是常见的后续工作：

- **告警**：用 Prometheus 的告警规则 + Alertmanager，把“站点不可用、证书快到期、服务停止、磁盘或内存不足”等条件写成规则，再接入钉钉、企业微信、邮件等渠道。**证书到期告警尤其值得做**，因为不留邮箱的证书续期失败时没有任何提醒。
- **监控机自己的监控**：监控机宕机时没有人告诉你。可以配一个外部的拨测服务（如 Uptime Kuma、healthchecks.io 或云厂商的站点监控）反过来盯着监控机。
- **应用层指标**：导入任务堆积、转换失败数、备份是否按时产生等，需要应用提供 `/metrics` 接口或额外的查询脚本。
- **日志**：本教程只监控指标，没有收集日志（Loki 等）。
- **备份与密钥登录**：见第 8 节和第 11 节的提醒。

# MDCx 目录监控与管理页

此目录为使用 MDCx 桌面容器的 Linux 部署添加一个独立的管理页。网页使用相对地址，默认挂在 HTTPS 站点的 `/mdcx/` 下。原版桌面仍可从侧栏打开。自动任务使用相同的 MDCx 引擎，单独运行，每次读取当前已保存的 JSON 配置，应用站点、翻译和图片选项。自动任务固定为普通刮削、单并发、生成 NFO、不移动或重命名原视频。原版桌面的手动操作仍按桌面配置执行。

## 工作方式

- 自动递归检查 /media/incoming，默认间隔 4 秒。已有视频和新视频都会处理。默认连续 60 秒大小和修改时间不变后入队。建议只把完成下载的文件放入监控目录。跳过隐藏目录、软链接、空文件、STRM 及不匹配当前媒体扩展名的文件。
- 同一文件系统上，在 /media/.mdcx-tmp 的独立临时目录创建视频硬链接。引擎成功且满足 NFO 写入设置后，整个目录移入 /media/A/相对父目录/视频名/，图片取决于下载选项及站点可用性。刮削失败或超时（15 分钟）时只在 /media/B/相对父目录/视频名/ 建立视频硬链接。不会复制视频。目录冲突、权限、配置等错误单列为异常。
- 视频的源路径与硬链接共用数据，不能对其中一份原地编辑。不要把输出指回输入。更新文件内容后若原目标被占用，先人工处理冲突。服务不会随源文件删除而清理输出。
- SQLite 记录文件路径、设备号、inode、大小、修改时间以及目录组合。重启时重新排队中断任务。失败可手动重试，成功后仅移除先前记录且仍指向同一源文件的 B 链接。暂停监控不终止运行中的任务。暂时停用时也可手动扫描。
- 本页仅显示监控服务记录。原版桌面的手动刮削、字幕等功能照常可用。关闭桌面版循环刮削、启动自动刮削、完成后退出，避免同时处理相同文件。

## 部署条件

此目录是现有部署的扩展。需要 Docker Compose、Nginx、已有 HTTPS 虚拟主机与 Basic Auth 密码文件，及包含本仓库代码、resources 和运行依赖的 Python 3.13 桌面镜像（/app 工作目录）。compose.yaml 中的镜像标签与 UID/GID 按本机调整。容器以非 root 用户运行。只挂载自己的媒体目录，不要授权访问其他项目。

1. 将 monitor 放在现有部署目录，与 config、media 同级。config/MDCx.config 内的路径应形如 /config/config.json。桌面版需使用 /var/run-mdcx/web.sock 提供 noVNC，路径设为 websockify。首次部署前备份原站点配置。
2. 修改 deploy.sh 中的 ubuntu、www-data 与 Nginx 路径以适配主机。mdcx.conf 依赖 /etc/nginx/mdcx.htpasswd。如未配置，请先创建并限制读取权限，在 HTTPS server 块中 include /etc/nginx/snippets/mdcx.conf。此脚本用于更新已配置的站点。确保登录凭证不进入仓库。
3. 在 monitor 目录运行 bash deploy.sh。服务使用 Unix socket，不映射公网端口。私密状态存于同级 monitor-data。新配置默认扫描 incoming，启用前检查其内容。路径可从设置页修改。
4. 运行 python3 test_monitor.py 测试路由。引擎冒烟测试在同一镜像中执行，建议使用隔离网络，设置 PYTHONPATH=/app、HOME=/tmp，挂载本目录至 /app/monitor 及只读的 /profile，再分别运行 python monitor/smoke_engine.py success 和 python monitor/smoke_engine.py fail。测试用模拟元数据代替站点返回。
5. 回滚时恢复 deploy.sh 输出的 Nginx 备份并测试重载，在 monitor 目录执行 sudo docker compose -p mdcxwatch down。保留媒体和状态目录，以及原版桌面服务。

## 双引擎设置

`#settings` 编辑经典自动任务。每次任务先读取桌面的 JSON，再合并监控数据库中的字段覆盖。经典引擎只创建硬链接，保留输入路径，新增过滤、字幕链接、文件命名和下载、水印、代理、翻译、NFO、演员等选项。关闭 NFO 时，仅可使用 {source} 和静态文本。模板可用 {source}、{number}、{year}、{studio}、{actor}、{title}、{series}、{director}。角标按 MDCx 的规则处理，经典任务仍为单并发。涉密字段通过标准输入传给工作进程，响应只返回已配置状态。服务器本地配置与数据库包含凭据，备份时请限制访问。

`#advanced` 在同一个登录入口接入独立 MDC-NG 服务的 12 组原生设置。洗版、通知、多目录覆盖、模型池等由增强引擎执行。点击增强任务与记录可查看其数据源、任务、演员和日志。两个引擎共享 media 目录，各自保存设置和任务记录。原桌面、经典监控、增强引擎三者的手动任务不会互相转换。增强引擎的修改不会改写桌面 JSON。本项目不打包第三方前端，运行时从 [MDC-NG 镜像](https://hub.docker.com/r/mdcng/mdc) 提供页面和 API。

### 启用增强监控

在 MDC-NG 增强 → 通用设置核对成功目录、失败归档方式和体积过滤规则。需要保留原视频时两处均选择硬链接，关闭删除、移动和覆盖。增强引擎本身也提供可能更改或删除原片的选项，修改前请确认目标。待当前任务结束后，进入监控目录，添加路径、开启并保存。经典服务发现目录相同或嵌套时会停止分派新任务，已开始的任务会继续。关闭增强监控后，经典服务恢复自身开关控制。两边历史没有互认，切换前可先暂停经典监控，避免再次扫描旧文件。

### 部署补充

- 本机 Docker 需要已有的 MDCx 桌面基础镜像。monitor 使用目录只读挂载部署，应用代码来自当前 Git 分支。MONITOR_REVISION 可传入当前 commit 短号。
- ng.yaml 需要 MDC-NG v1.50.8。独立配置在 ../ng-settings/config，Web 服务绑定 127.0.0.1:9218，Nginx 经 /mdcx/plus/ 转发，沿用现有 Basic Auth。ng-location.conf 中路由适配特定版本，更新镜像前要复测设置、资源、登录和回调。第三方回调需支持站点认证，外部触发令牌请通过 X-Webhook-Token 传入。
- 恢复或重装时应分别备份 config、monitor-data、ng-settings/config。不要将凭据提交至 Git。增强引擎使用单独进程运行，完全停用时还需执行 sudo docker compose -p mdcxng -f ng.yaml down。

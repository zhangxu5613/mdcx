# MDCx 目录监控与管理页

此目录为使用 MDCx 桌面容器的 Linux 部署添加一个独立的管理页。网页使用相对地址，默认挂在 HTTPS 站点的 `/mdcx/` 下。原版桌面仍可从侧栏打开。自动任务使用相同的 MDCx 引擎，单独运行，每次读取当前已保存的 JSON 配置，应用站点、翻译和图片选项。自动任务固定为普通刮削、单并发、生成 NFO、不移动或重命名原视频。原版桌面的手动操作仍按桌面配置执行。

## 工作方式

- 自动递归检查 /media/incoming，间隔 4 秒。已有视频和新视频都会处理。默认连续 60 秒大小和修改时间不变后入队。建议只把完成下载的文件放入监控目录。跳过隐藏目录、软链接、空文件、STRM 及不匹配当前媒体扩展名的文件。
- 同一文件系统上，在 /media/.mdcx-tmp 的独立临时目录创建视频硬链接。引擎成功并写出 NFO 后，整个目录移入 /media/A/相对父目录/视频名/，图片取决于下载选项及站点可用性。刮削失败或超时（15 分钟）时只在 /media/B/相对父目录/视频名/ 建立视频硬链接。不会复制视频。目录冲突、权限、配置等错误单列为异常。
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

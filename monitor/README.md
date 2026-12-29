# MDCx 目录监控与管理页

此目录为使用 MDCx 桌面容器的 Linux 部署添加一个独立的管理页。网页使用相对地址，默认挂在 HTTPS 站点的 `/mdcx/` 下。自动任务使用相同的 MDCx 引擎，单独运行，首次从现有 JSON 导入默认值，应用站点、翻译和图片选项。自动任务固定为普通刮削、单并发、默认生成 NFO、不移动或重命名原视频。原版桌面的手动操作仍按桌面配置执行。

## 工作方式

- 默认递归检查 /media（已有部署保留保存的路径），默认间隔 4 秒。已有视频和新视频都会处理。默认连续 60 秒大小和修改时间不变后入队。建议只把完成下载的文件放入监控目录。跳过隐藏目录、软链接、空文件、STRM 及不匹配当前媒体扩展名的文件。
- 同一文件系统上，在 /media/.mdcx-tmp 的独立临时目录创建视频硬链接。引擎成功且满足 NFO 写入设置后，整个目录移入 /media/A/相对父目录/视频名/，图片取决于下载选项及站点可用性。刮削失败或超时（15 分钟）时只在 /media/B/相对父目录/视频名/ 建立视频硬链接。不会复制视频。目录冲突、权限、配置等错误单列为异常。
- 视频的源路径与硬链接共用数据，不能对其中一份原地编辑。不要把输出指回输入。更新文件内容后若原目标被占用，先人工处理冲突。服务不会随源文件删除而清理输出。
- SQLite 记录文件路径、设备号、inode、大小、修改时间以及目录组合。重启时重新排队中断任务。失败可手动重试，成功后仅移除先前记录且仍指向同一源文件的 B 链接。暂停监控不终止运行中的任务。暂时停用时也可手动扫描。
- 本页仅显示监控服务记录。原版桌面的手动刮削、字幕等功能照常可用。关闭桌面版循环刮削、启动自动刮削、完成后退出，避免同时处理相同文件。

## Docker 硬链接目录

只绑定一次共同父目录，例如 `/home/ubuntu/mdcx/media:/media`。不要再分别挂载 /media/A、/media/B 或源子目录。独立的 bind mount 即使显示相同设备号，也可能返回 EXDEV。源文件、临时区、成功目录和失败目录需要在同一个支持硬链接的文件系统及挂载内。

监控根目录 /media 时，自动和手动扫描均按完整路径剪枝，排除当前成功、失败、临时目录和额外挂载。更深层同名 A、B 目录不受影响。子目录作为源时仍要求与两个输出目录互不嵌套。切换监控根目录会改变相对输出路径和去重记录的目录组合，已有文件可能重新入队。

## 部署条件

此目录是现有部署的扩展。需要 Docker Compose、Nginx、已有 HTTPS 虚拟主机与 Basic Auth 密码文件，及包含本仓库代码、resources 和运行依赖的 Python 3.13 桌面镜像（/app 工作目录）。compose.yaml 中的镜像标签与 UID/GID 按本机调整。容器以非 root 用户运行。只挂载自己的媒体目录，不要授权访问其他项目。

1. 将 monitor 放在现有部署目录，与 config、media 同级。config/MDCx.config 内的路径应形如 /config/config.json。桌面版需使用 /var/run-mdcx/web.sock 提供 noVNC，路径设为 websockify。首次部署前备份原站点配置。
2. 修改 deploy.sh 中的 ubuntu、www-data 与 Nginx 路径以适配主机。mdcx.conf 依赖 /etc/nginx/mdcx.htpasswd。如未配置，请先创建并限制读取权限，在 HTTPS server 块中 include /etc/nginx/snippets/mdcx.conf。此脚本用于更新已配置的站点。确保登录凭证不进入仓库。
3. 在 monitor 目录运行 bash deploy.sh。服务使用 Unix socket，不映射公网端口。私密状态存于同级 monitor-data。新配置默认扫描 incoming，启用前检查其内容。路径可从设置页修改。
4. 运行 python3 test_monitor.py 测试路由。引擎冒烟测试在同一镜像中执行，建议使用隔离网络，设置 PYTHONPATH=/app、HOME=/tmp，挂载本目录至 /app/monitor 及只读的 /profile，再分别运行 python monitor/smoke_engine.py success 和 python monitor/smoke_engine.py fail。测试用模拟元数据代替站点返回。
5. 回滚时恢复 deploy.sh 输出的 Nginx 备份并测试重载，在 monitor 目录执行 sudo docker compose -p mdcxwatch down。保留媒体和状态目录，以及原版桌面服务。

## 单引擎设置

监控和网页手动扫描都使用本仓库 MDCx。首次启动将配置导入 monitor-data/defaults.json，此后设置和记录存入 monitor-data/monitor.db。桌面 JSON 变化不再影响网页任务。敏感字段不回显，备份应限制访问。现有服务器基础镜像上通过 Dockerfile 添加 Chromium，deploy.sh 从当前分支只读挂载 monitor。部署前设置 MONITOR_REVISION 为 git rev-parse --short HEAD。旧版独立增强容器应停止并保留其数据备份，新版本不需要它。原独立桌面如需要仍可通过 vnc.html 访问。

- 数据源 #providers。勾选启用允许调用该站点。在站点配置中指定适用类型，部分站点支持自定义域名。特殊番号沿用 MDCx 专用来源。多站模式按影片类型和字段优先级的交集取值。单站模式优先使用指定网站。连接测试使用已保存的代理和站点，直接请求首页，不带登录信息，不跟随跳转。只统计 HTTP 2xx 的平均响应耗时。动态片商官网没有统一测试地址。禁用网站不会自动清除它的优先级。
- 字段优先级 #settings/priorities。选择字段，勾选候选站点，用箭头调整顺序。凭据在网络代理中设置。修改后需保存，后续任务使用新设置。
- 多目录共用过滤和输出规则。可用带 Basic Auth 和 X-Webhook-Token 的 POST /mdcx/trigger 提醒开启的监控重新扫描。令牌至少 24 位。通知由独立的 Webhook 与 Telegram 开关控制，启用前确认可向接收方发送文件信息。
- 洗版默认关闭。只比较成功记录中同番号且能验证源硬链接的目录，评分使用文件名分辨率、字幕标记、文件大小。自动替换保留原视频，将旧目录移至输出根下 .mdcx-trash，不自动清空。复杂目录请人工确认。建议先模拟演练。
- 本实现不依赖 MDC-NG。其专用插件、独立演员库、远程删除、云盘 STRM、模型池等不随本模块安装。

## 数据源部署与验收

本版需要将同一提交的仓库放在部署目录下的 source，Compose 将 source/mdcx 和 monitor 同时只读挂载。单独复制 monitor 无法提供新增爬虫。在仓库根目录运行 python3 -m unittest monitor.test_monitor monitor.test_catalog。服务器可在隔离临时目录用 python monitor/live_test.py carib 010125-001 或 python monitor/live_test.py avsox 010125-001 做真实接口验证。请在容器设置 PYTHONPATH=/app、HOME=/tmp，测试不会修改媒体库。

- #providers 包含 42 个影片源。新增 Avbase、Avmoo、Avsox、Carib、Hbox_jp、Miss_av、StashDB、Xiao_huang_shu。启用只表示允许调用。首次迁移在已有非空分类和字段末尾追加候选，保留原顺序。按影片分类选择候选，再按字段优先级取值，也可开启分类顺序优先。自定义识别词按列表先后匹配，番号优先于路径。
- 展开「配置」可修改限流、代理、UA、Cookie、字段屏蔽及适配器支持的域名。旧站点的请求设置作用于共用 HTTP 客户端，不接管独立浏览器和图片 CDN。并发与冷却按进程控制。自动检测默认关闭。查询统计包含预览和实际刮削，测速单独计数。预览信息不落入影片记录。Hbox_jp 推荐使用 HBOX-内容编号。片商官网动态确定，无固定测速入口。
- #settings/actors 提供 Gfriends、Graphis、TMDB、Wikidata、ThePornDB 的查询和排序。需要写入本地演员资料时开启演员补全及 NFO，结果位于 A 的影片目录内 .actors 子目录。资料查询需要将姓名提交给选中的网站。仅成功匹配的资料才落盘。媒体服务器的原有演员同步功能仍单独控制。
- StashDB 在影片源配置填写 Key，TMDB 在演员源配置填写密钥，ThePornDB 复用网络代理中的 Token。站点登录及可达性由部署网络决定。仅当明确需要且信任目的站点时才配置 Cookie 或独立代理。修改自定义域名时请检查并清空旧 Cookie。请勿将本地配置、数据库及备份上传到仓库。

## 文件去重

在「设置 → 文件去重」配置。默认只比较同一组监控和输出路径下、成功生成且仍能核实的硬链接。新任务先按大小筛选，再检查设备号和 inode。独立副本先比对首、中、尾各最多 1 MiB，再校验完整 SHA-256。SQLite 缓存指纹，默认串行读取。只有确认相同时才跳过，不移动、删除或替换任何源视频。若只有失败记录，换名或复制后按新名称刮削，原 B 链接保留。

「重复文件」列出匹配记录，已跳过的可点「单独刮削」绕过去重一次。可选的重复归档只为跳过的视频创建额外硬链接，位于 /media/.mdcx-duplicates/任务编号/，默认关闭。关闭完整校验后，分段相同仅提示。可选的 FFmpeg 画面比对按时长和 20%、50%、80% 三帧的差异哈希筛选，有误报和漏报，增加读盘及解码开销，默认关闭。相似视频仍正常刮削。设置仅作用于后续任务，历史记录不会批量重跑。

## 本次更新（v1.1.10）

1. **PCIe 详情补齐属性**（Windows + Linux 都有，仍然免管理员、不读原始配置空间）：
   - Windows 把 `pciprop.h` 里剩下的 `DEVPKEY_PciDevice_*`（pid 1–8、13–35）全读出来，
     值一律给头文件里的原始宏名 + 原始数值，不翻译：设备类型、当前速度/模式、class code
     （BaseClass / SubClass / ProgIf）、当前/最大 TLP 负载、最大读请求大小、Express 规范版本、
     中断支持位掩码、MSI 消息数上限、BAR 类型计数（四个 `DevProp_PciDevice_*BarCount` 宏）、
     AER 能力 / 固件优先错误处理 / 不可纠正错误掩码与严重性 / 可纠正错误掩码 / ECRC /
     错误上报 / 根端口错误上报、S0 唤醒、SR-IOV、标签 ID 与字符串、ACS 支持 / 上游兼容性 /
     能力寄存器、ARI、ATS、需要保留内存区、原子操作
   - 属性类型认不出来时只给原始字节 + `type 0x..`，不猜语义；
     `CurrentSpeedAndMode` 按头文件只对传统 PCI / PCI-X 有效，PCIe 设备上不给误导性的速度名
   - Linux 补 sysfs 里对应的属性，值原样：`msi_bus` + `msi_irqs` 列表、`power_state`、`enable`、
     `ari_enabled`、`broken_parity_status`、`d3cold_allowed`、`dma_mask_bits` /
     `consistent_dma_mask_bits`、`local_cpulist`、`aer/` 与 `aer_dev_*`、`sriov_totalvfs` /
     `sriov_numvfs`、`iommu_group`、`reset_method`、`modalias`
2. **接收区 `Ctrl+A` 全选**（Windows + Linux）：连接 / 未连接都生效；Windows 只在焦点在接收区时
   接管（左侧输入框保留自己的全选）。按需求**不再提供发 `^A` 的快捷键**，右键菜单「全选」仍在。
   注意：有选区时接收区刷新会暂停（和手动拖选一致），复制完点一下接收区取消选区就恢复
3. **串口终端改按 UTF-8 解码，并保护控制字符不被多字节解码器吞掉**（修 Linux 启动日志乱码）：
   - 原来串口输入按 GBK 解码（Windows `GB2312` / CP936，Linux `gbk`），而设备输出是 UTF-8，
     `…`（`E2 80 A6`）被解成「鈥」+ 一个孤立字节；更糟的是 GBK 把那个孤立字节当首字节，
     把紧跟的 `ESC`（`0x1B`）当尾字节吞掉，ANSI 的 `ESC[0m` 就只剩 `[0m` 露在屏幕上
   - 现在两平台都按 UTF-8 解码，并按字节切段：C0 控制字符（`0x00–0x1F`、`0x7F`，含 ESC）
     **绝不喂给多字节解码器**；跨分片没写完的 UTF-8 序列留到下一批接着解，被控制字符打断的
     残缺序列出 `U+FFFD`；发送方向一并改成 UTF-8
4. **窗口标题版本号升到 v1.1.10**：`Charles 的串口调试小助手 v1.1.10` / `Charles Serial Tool v1.1.10`

## 本次更新（v1.1.9）

1. **新增「USB 设备信息」/「PCIe 设备信息」面板**（Windows + Linux 都有）：左侧「工具」组里两个按钮，
   点哪个就以哪个模式打开，**嵌在控制区和接收区之间**（和计算器 / NES 同一个位置，可以同时开着），
   再点一次当前那个收起、点另一个只换模式；面板有焦点时按键归面板，不会漏到终端。
   上面是树，下面是当前节点的详情，「复制」把详情放进剪贴板
   - **Windows · 刷新（免管理员）**：SetupAPI 枚举 `USBROOT` / `USB`，按父设备实例 ID 串成
     根 hub → hub → 复合设备 → 接口的拓扑；PCIe 用 `PCI` 枚举器，从
     `DEVPKEY_PciDevice_CurrentLinkSpeed` / `CurrentLinkWidth` / `MaxLinkSpeed` / `MaxLinkWidth`
     读链路状态（不读配置空间、不装驱动）
   - **Windows · 深度扫描**：直接对主机控制器和每个 hub 下发 `usbioctl.h` 的 IOCTL，拿到 USBView 那一层的东西：
     每个端口的连接状态、协商速度、设备地址、是否 hub、供电方式、连接器（能认出 Type-C），
     以及设备 / 配置 / 接口 / 端点 / 字符串 / BOS 描述符。
     **原因信息不翻译**：端口连接状态直接给 `usbioctl.h` 的 `USB_CONNECTION_STATUS` 原始枚举名 + 数值
     （如 `DeviceFailedEnumeration (2)`、`DeviceNotEnoughPower (5)`），打开设备 / 下发 IOCTL 失败
     也只给原始 API 名 + Win32 错误码，方便和 USBView、微软文档逐字对照。
     速度、Hub 类型、USB 类别、端点类型、供电方式、BOS 能力名、端口连接器标志同样改成
     头文件 / 规范里的原始英文名 + 原始数值，界面只保留字段名是中文
     **实测 Windows 11 上普通用户就能扫**，不用提权；只有真的被拒绝访问时才拉起提权子进程
     （`--usb-deep-scan`）重跑，UAC 点取消就只提示
   - **PCIe 也是树**（不是平铺列表）：Windows 按父设备实例 ID、Linux 按 sysfs 父目录串父子，
     桥下面的设备挂在桥节点下；节点文字带 `[bus:device.function]` 前缀，有下级的节点标 `[+N]`；
     详情里多一行「父设备」
   - **Linux**：直接读 `/sys/bus/usb` 和 `/sys/bus/pci`，不需要 root，也不需要 `lsusb` / `lspci`；
     装了 hwdata（`usb.ids` / `pci.ids`）就用来补厂商和设备名
   - 详情框高度跟着内容走：正好放下当前节点的键值行，不折行、末尾不留空白行；
     横向、纵向滚动条都有，长行（硬件 ID、描述符原始字节）不会被截断，太长时自己出滚动条
2. **「记录日志」默认开启**（Windows + Linux）：启动就建 `log_<端口>_<时间>.log`，
   取消勾选 / 关窗口正常收尾（写「=== 日志结束 ===」）；保存目录不可写时自动取消勾选并提示
3. **修左侧功能区重叠**：「数据管理」分组标题原先被「显示选项」的下边框压住（两组重叠 6px），
   整体加了 24px 竖向余量；终端区仍是 80 列 × 50 行
4. **修 Linux 首次打开面板的模式的 bug**：第一次点「PCIe 设备信息」打开的其实是 USB 视图
   （首次打开只调了 `refresh()`、没把模式传进去），现在先定模式再扫
5. **窗口标题版本号升到 v1.1.9**：`Charles 的串口调试小助手 v1.1.9` / `Charles Serial Tool v1.1.9`

如实说明：面板里的 `V2 连接标志` 是驱动对这条连接的报告，实测纯 USB 2.0 设备也会被标成"支持 SuperSpeed"，
所以原样列出并附原始十六进制值；`bSSCapabilities` 按 `usbspec.h` 只解 bit1 = LTM Capable
（U1 / U2 位并不存在），其余位和原始值一并列出；BOS 的 `bDevCapabilityType` 只解码 `usbspec.h`
里查得到的取值，其余标 `Unknown` 并保留原始字节。

## 本次更新（v1.1.8）

1. **新增「Try it !」NES 模拟器**（Windows + Linux 都有）：左侧「工具 → Try it !」打开，
   **嵌在控制区和接收区之间**（和计算器同一个位置，两者可以同时开着），再点一次收起；
   模拟器有焦点时按键只进手柄，不会漏到终端
   - 内置一个演示 ROM（色带背景 + 8 个精灵 + 方波旋律），也可以「打开 ROM」加载自己的 `.nes` 文件；
     **不内置任何商业 ROM**
   - 支持 NROM(0) / MMC1(1) / UxROM(2) / CNROM(3) / MMC3(4) 五种 mapper
   - 256×240 画面最近邻放大 2 倍；2A03 APU 声音（方波 ×2 / 三角波 / 噪声 / DMC），可静音
   - 手柄：画面下方始终显示当前按键映射，默认 方向键 = 十字键，`X` = A，`Z` = B，`Enter` = Start，`Shift` = Select
   - **按键映射可改**：点「按键设置」，8 个动作各一行，点「修改」后按下手柄要用的键（`Esc` 取消）；
     新键已被别的动作占用时两边自动对调，「恢复默认」一键还原
2. **Windows 版直接复用开源的 EmuNes（MIT）的 NesCore**，源码放在 `nescore/` 并保留许可证；
   音频输出没有用 NesCore 原本依赖的 NAudio，改成自己用 Win32 `waveOut` 直接播
   - 顺手修掉 NesCore 的一个 MMC3 缺陷：上电时 CHR bank 寄存器没初始化，游戏第一次写 `$8000` 之前
     画面是一片错位的图块
3. **Linux 版自带一套纯标准库的 NES 内核**（CPU / PPU / APU / mapper），不引入任何第三方依赖，
   单文件体积不变；纯 Python 约 30 fps，声音按实际帧率重采样，和画面一起慢但不会断断续续
4. **窗口标题版本号升到 v1.1.8**：`Charles 的串口调试小助手 v1.1.8` / `Charles Serial Tool v1.1.8`

已知限制：MMC3 的 IRQ / A12 时序是近似实现，blargg 的 `mmc3_1` / `mmc3_5` 这类专门折腾时序的
测试 ROM 过不了（Windows 版停在 `Failed #2`，Linux 版停在 `Failed #3`）；普通 MMC3 游戏不受影响。

## 本次更新（v1.1.7）

1. **Linux 版：左侧功能区和计算器区域大小固定**，不再跟着窗口变
   - 两块都只钉在左上角、宽高写死，窗口拉宽 / 拉高时只有接收区伸缩
   - 高度按**各自内容收口**（两者取同一个值，上下边缘仍然对齐），不会留大片空白
2. **窗口标题版本号升到 v1.1.7**：`Charles 的串口调试小助手 v1.1.7` / `Charles Serial Tool v1.1.7`

## v1.1.6 更新

1. **程序员计算器支持复制 / 粘贴**：主显示和四进制行都有右键菜单「复制 / 粘贴」，
   `Ctrl+C` / `Ctrl+V` 按当前进制处理；粘贴非法内容时整体拒绝、状态不变
2. **BIN 行在 QWORD 下拆成两行**（高 32 位 / 低 32 位），字号和其它进制行一样大
3. **面板整体收窄、键盘按键缩小**（Windows 26–42 px / Linux 40 px）；修掉「显示计算器时接收区被拉宽、
   右边框被裁掉」的问题（终端仍是 80 列 × 50 行）
4. **计算器区域加和左侧功能区一样的外框**（标题「程序员计算器」），面板内所有区块左右边缘对齐，
   位宽行 / 位运算行 / 数字键盘的纵向间距统一为 8 px
5. **操作区三栏整体垂直居中**，四进制下面加一条分隔线；两条分隔线（四进制下面、位图上面）上下都留白
6. **外框和左侧功能区纵向对齐**（同一个上边缘、同一个下边缘）；外框只钉在左上角，
   窗口怎么变里面的元素都不会散开
7. **窗口标题版本号升到 v1.1.6**：`Charles 的串口调试小助手 v1.1.6` / `Charles Serial Tool v1.1.6`
8. 两个平台共用同一套内核规则，用 264 条命令的脚本逐条比对过，结果完全一致

## v1.1.5 更新

1. **新增程序员计算器**（Windows + Linux 都有）：左侧「工具 → 程序员计算器」打开，
   **嵌在控制区和接收区之间**（不弹窗），显示时窗口加宽、接收区整体右移，终端仍是 80 列 × 50 行；
   再点一次收起。计算器有焦点时按键只进计算器，不会漏到终端
   - 界面按 Windows 计算器的程序员页排布：算式 + 主显示 → HEX / DEC / OCT / BIN 四行（点哪行按哪行输入）
     → QWORD / DWORD / WORD / BYTE 位宽按钮 → 「位运算 ▼」「移位 ▼」下拉 → 键盘 → 底部的 64 位位图
   - 四则运算、位运算（AND / OR / NOT / NAND / NOR / XOR）、移位（算术 / 逻辑 / 循环 / 带进位循环）、
     位宽切换、64 位位图点击翻转、键盘输入
   - 没有历史记录面板和记忆功能；括号（表达式栈）不支持
   - 两个平台共用同一套内核规则，用 184 条命令的脚本逐条比对过，结果完全一致
2. **窗口标题版本号升到 v1.1.5**：`Charles 的串口调试小助手 v1.1.5` / `Charles Serial Tool v1.1.5`

## v1.1.4 更新

1. **修复终端里按 Tab 补全时焦点跳到左侧功能区**：Tab 是 WinForms 的"对话框键"，
   消息直接进 `ProcessDialogKey` 做焦点切换、根本不触发 `KeyDown`（`KeyPreview` 也拦不住）。
   改为在 `ProcessCmdKey` 里拦截：`Tab` 发 `0x09`、`Shift+Tab` 发 `ESC [ Z`（反向补全），焦点不动。
   Linux 版顺手补上 `ISO_Left_Tab`（X11 上 Shift+Tab 的 keysym）
2. **窗口标题带版本号**：`Charles 的串口调试小助手 v1.1.4` / `Charles Serial Tool v1.1.4`，
   同时开多个窗口或对比新旧版本时一眼能分清

## v1.1.3 起的重要更新

1. **终端真正支持中文**：按东亚宽度建模——汉字 / 全角 / emoji 占 2 格，组合字符与零宽字符不占列，
   覆盖、退格、EL/ED 擦除跨双宽字符时整格处理，不会出现"半个汉字"
2. **渲染对齐**：Windows 用 Consolas + 中文字体，字号按**实测宽度**换算成"1 个全角 = 2 个半角格"；
   Linux 用带 CJK 的等宽字体（内置 Noto Sans Mono CJK SC，半角:全角正好 1:2）
3. **emoji 单独配字体**：Windows 用 Segoe UI Emoji；Linux 优先系统的彩色 emoji，
   系统一个都没有时用内置的单色 Noto Emoji（约 2 MB），字号同样按实测宽度换算
4. **修复 SSH 输入中文乱码**：Windows 版往 ssh 的 stdin 写数据时显式用 UTF-8
   （原来用系统编码，中文 Windows 上是 GBK/936，发到 UTF-8 服务器上就是乱码）
5. **修复光标定位**：CUP / CUU / CUD 的行号改为相对**屏幕窗口**（最后 50 行），`[2J` 只清屏幕、
   保留回滚区；补上 CHA(`G`) / VPA(`d`) / HVP(`f`)

## 完整功能

1. 串口可以工作
2. SSH 可以工作，支持硬件密钥（sk-）、ProxyJump、`~/.ssh/config` 别名
3. 支持终端模式操作（ANSI 颜色 / 光标定位 / OSC）
4. 支持高精度时间戳和绝对时间戳
5. 日志记录、HEX 显示、复制粘贴
6. **新增 Linux 版**：功能与 Windows 版一致，零第三方依赖
7. **新增程序员计算器**：嵌在控制区和接收区之间，四进制显示 + 位宽切换 + 位运算 / 移位 + 64 位位图
8. **新增 NES 模拟器**：「工具 → Try it !」，嵌在控制区和接收区之间，内置演示 ROM + 可加载 `.nes`，带 APU 声音

## 下载

| 平台 | 文件 | 说明 |
|------|------|------|
| Windows | `CharlesToolBox-<版本号>.exe` | 单文件，约 1 MB，无需安装 .NET SDK（Windows 10/11 自带 .NET Framework 4.x），可任意改名 |
| Linux | `CharlesToolBox-<版本号>-linux-x86_64` | 单文件，约 45 MB，**不需要装 Python**，glibc >= 2.14（CentOS 7 / Ubuntu 16.04 及以上） |

### Linux 用法

```bash
chmod +x CharlesToolBox-*-linux-x86_64
./CharlesToolBox-*-linux-x86_64
```

- 需要图形环境（`$DISPLAY` 或 `$WAYLAND_DISPLAY`）
- 串口需要用户属于 `dialout` 组：`sudo usermod -aG dialout $USER`（重新登录生效）
- 内置思源黑体等宽版（Noto Sans Mono CJK SC，SIL OFL 1.1），系统没有中文字体也不会出现方块；
  另内置单色 Noto Emoji（约 2 MB）作为 emoji 兜底，系统装了彩色 emoji 字体时不会被选中
- 首次运行会把字体安装到 `~/.local/share/serial-tool/fonts` 并写用户级 fontconfig 配置；
  设 `SERIALTOOL_NO_FONT_INSTALL=1` 可跳过，删除该目录与
  `~/.config/fontconfig/conf.d/50-serial-tool.conf` 即可撤销

### 可选环境变量

| 变量 | 作用 |
|------|------|
| `SERIALTOOL_DEBUG=1` | 打印实际选用的界面/终端/emoji 字体 |
| `SERIALTOOL_NO_FONT_INSTALL=1` | 不做内置字体的持久化安装 |

### 窗口标题与弹窗

标题固定为纯 ASCII 的 `Charles Serial Tool`。标题栏由窗口管理器绘制、不共享本进程的 fontconfig
配置，WM 环境缺中文字体时中文标题会显示成方块，所以直接用英文，界面内部仍是中文。

弹窗不再依赖系统字体：

- 弹窗标题（WM 绘制）全部用 ASCII：`Notice` / `Error` / `Select Private Key File` / `Select Log Directory`
- 弹窗正文与按钮：Tk 原生弹窗默认用 `TkCaptionFont` / `TkDefaultFont` 等系统字体，现统一改成
  进程内选中的中文字体（打包版即内置的 Noto Sans Mono CJK SC）
- Tk 自带文案（文件选择框的 Open / Cancel / File name 等）强制 `msgcat` 语言为 `en`

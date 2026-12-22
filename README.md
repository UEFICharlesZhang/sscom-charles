# Charles 的串口调试小助手

[![Build](https://github.com/UEFICharlesZhang/sscom-charles/actions/workflows/build.yml/badge.svg)](https://github.com/UEFICharlesZhang/sscom-charles/actions/workflows/build.yml)

Windows 串口 + SSH 二合一终端工具。

## 功能

- **串口**：COM 口连接、波特率/数据位/停止位/校验/流控、DTR/RTS
- **SSH**：系统 ssh.exe 引擎（FIDO 硬件密钥 sk-、ProxyJump、~/.ssh/config 别名、agent）
  + SSH.NET 密码认证（内嵌资源，无需外部 dll）
- **终端**：网格渲染（颜色/光标定位/ANSI/OSC）、全键盘交互（功能键/方向键/Ctrl 组合）、
  HEX 显示、时间戳（行首，绝对/高精度两种格式）
- **日志**：**默认开启**（勾选即记，随时可取消）、保存目录可选、连接成功自动回写 ~/.ssh/config
- **程序员计算器**：嵌在控制区和接收区之间的嵌入式面板（不弹窗），四进制 + 位运算 + 64 位位图
- **NES 模拟器**：「工具 → Try it !」打开，嵌在控制区和接收区之间；内置演示 ROM + 可加载 `.nes`，带 APU 声音
- **设备信息**：「工具 → USB 设备信息 / PCIe 设备信息」打开，USB 拓扑（USBView 那一层）+ PCIe 设备列表，Windows / Linux 都有
- 单文件 exe（SSH.NET 库嵌入资源），像素马里奥图标

## 编译

环境要求：Windows 10/11（自带 .NET Framework 4.x），无需安装任何 SDK。

也可直接下载 [Releases](https://github.com/UEFICharlesZhang/sscom-charles/releases) 中的 exe，无需自行编译。

```
build.bat
```

产物：`CharlesToolBox.exe`（约 1 MB，无外部依赖，可任意改名）

两个平台的二进制名统一为 `CharlesToolBox`：Windows 是 `CharlesToolBox.exe`，
Linux 是 `CharlesToolBox`（Release 资产 `CharlesToolBox-<版本号>-linux-x86_64`）。

## 文件说明

| 文件 | 说明 |
|------|------|
| `MainForm.cs` | 全部源码（MainForm 界面逻辑 + TermScreen 终端模型 + Program 入口） |
| `ProgCalc.cs` | 程序员计算器（ProgCalc 内核 + CalcPanel 界面） |
| `NesPanel.cs` | NES 模拟器区域（NesScreen / WaveOutPlayer / NesPanel，内嵌演示 ROM） |
| `DevPanel.cs` | 设备信息面板（`DevNode` 树节点 + 序列化 + TreeView/详情 UI） |
| `DevEnum.cs` | 设备枚举：SetupAPI 免管理员部分（USB 拓扑 / PCIe 链路）+ 驱动键映射 + 提权子进程入口 |
| `UsbDeep.cs` | USB 深度扫描：hub / 主机控制器 IOCTL（拓扑、端口、速度、供电、描述符） |
| `nescore/` | vendored 的 EmuNes NesCore 源码（MIT），已做 C# 5 兼容，附 `LICENSE` |
| `build.bat` | 编译脚本 |
| `Renci.SshNet.dll` | SSH.NET 2020.0.1（编译期引用，运行时从 exe 内嵌资源加载） |
| `app.ico` | 程序图标 |
| `gen_icon3.cs` | 图标生成工具源码（像素马里奥，可选，重新生成 app.ico 用） |

重新生成图标（可选）：

```
%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe /out:gen_icon3.exe gen_icon3.cs
gen_icon3.exe    rem 输出 app.ico
```

## 配置

- SSH 地址下拉自动读取 `~/.ssh/config`，选择别名即自动填充
- 新主机连接成功后自动追加到 config
- 终端键盘输入直接发到串口/SSH（方向键/功能键为标准 VT100 序列）

## Linux 版

`linux/serial_tool.py` —— 单文件 Python 3 程序，功能与 Windows 版一致，**零第三方依赖**。

| 项目 | 实现 |
|------|------|
| 串口 | 标准库 `termios` + `select`（不需要 pyserial） |
| SSH | 系统 `ssh` 命令（密钥 / ssh-agent / 硬件密钥 sk- / ProxyJump / config 别名） |
| 终端 | 网格模型 + tkinter `Text` 标签着色（与 Windows 版算法一致） |
| 图标 | 代码内生成像素马里奥 PNG（标准库 zlib，无外部图片文件） |
| 字体 | 打包版内置 Noto Sans Mono CJK SC（OFL）；源码运行时从系统字体里按优先级挑 |
| 设备信息 | 直接读 `/sys/bus/usb` 和 `/sys/bus/pci`（不需要 root，也不需要 `lsusb` / `lspci`） |

### 免安装单文件版（推荐）

`linux/dist/CharlesToolBox` —— 单个 ELF 可执行文件，**目标机器不需要装 Python**（二进制名和 Windows 版 `CharlesToolBox.exe` 一致）：

```bash
chmod +x CharlesToolBox
./CharlesToolBox
```

- 约 44 MB（含 Python 解释器 + tkinter + **内置中文字体**），仅依赖系统 `libc/libdl/libpthread/libz`
- glibc 需求 **>= 2.14**，CentOS 7 / Ubuntu 16.04 及以上可直接运行
- **自带思源黑体等宽版 Noto Sans Mono CJK SC**（SIL OFL 1.1，约 16 MB）：
  目标机器一个中文字体都没装也不会出现方块
  - 覆盖 GBK 全部汉字（含生僻字）、繁体、制表符 `┌─└│█`、箭头、`✓` 等终端常用符号
  - 启动时自动把内置字体注册到 fontconfig，并按优先级挑选界面/终端字体
  - 系统已有中文字体时优先用系统的（内置字体只是兜底候选）
  - 真的找不到中文字体时会在状态栏标红提示，而不是默默显示方块
  - 首次运行还会把字体复制到 `~/.local/share/serial-tool/fonts/` 并写一份用户级
    fontconfig 配置（`~/.config/fontconfig/conf.d/50-serial-tool.conf`），
    让窗口管理器标题栏和其它程序也能用上中文；设 `SERIALTOOL_NO_FONT_INSTALL=1` 可跳过，
    删除这两个位置即可完全撤销
- 需要图形环境（`$DISPLAY` 或 `$WAYLAND_DISPLAY`）；无显示器时会给出中文提示并退出
- 串口需要用户属于 `dialout` 组：`sudo usermod -aG dialout $USER`（重新登录生效）

重新打包：

```bash
cd linux && ./build.sh      # 自动下载 portable Python（manylinux2014）+ PyInstaller
```

### 源码方式运行

```bash
# 依赖：python3 + tkinter（发行版仓库自带）
sudo apt install python3-tk        # Debian/Ubuntu
sudo dnf install python3-tkinter   # Fedora/RHEL
sudo pacman -S tk                  # Arch

python3 linux/serial_tool.py
```

### 与 Windows 版的差异

- 不含 SSH 密码认证（Linux 下由系统 `ssh` 自行处理密钥/agent/交互）

### SSH 密码框（Linux 版）

Linux 版用管道拉起 `ssh`，没有伪终端，所以 ssh 想问密码时没处问。加了密码框后，
程序会生成一个极小的 askpass 脚本交给 ssh（**零依赖，不需要 `sshpass`**）：

| 项 | 说明 |
|------|------|
| 触发 | 密码框非空时才启用；留空则行为不变（只用密钥 / agent） |
| 机制 | `SSH_ASKPASS` + `SSH_ASKPASS_REQUIRE=force`，ssh 主动问密码时由脚本应答 |
| 密码去向 | 只走子进程环境变量；**不进 argv、不进脚本文件、不写 `~/.ssh/config`、不写日志** |
| 清理 | 断开连接或退出时立即删除临时 askpass 目录 |
| 优先级 | 密钥 / agent 仍然优先，ssh 只有在需要密码时才会调用 askpass |

注意：

- 密码会以环境变量形式出现在 `ssh` 进程的 `/proc/<pid>/environ`，**同用户和 root 可读**
  （`sshpass` 这类工具也是这个水平）
- 私钥本身带 passphrase 时，ssh 的 passphrase 提示也会由同一个密码回答，两者会混——
  这种场景建议用 ssh-agent
- 密码框内容不会落盘；需要每次重连都重新输入的话清空即可
- 从下拉选择别名时，连接仍把别名交给 `ssh` 解析（Windows 版选别名后会改用 HostName，
  导致 ProxyJump 等 config 项失效）
- 串口下拉框可手动输入设备路径（如 `/dev/pts/3`），扫描不到的非标准设备也能用
- 1.5 停止位在 termios 下不支持，按 2 位处理
- 接收区键盘输入只在接收区获得焦点时发送到终端（Windows 版为全局拦截）

### 窗口标题与弹窗

标题固定为纯 ASCII 的 `Charles Serial Tool`。标题栏由**窗口管理器**绘制，不共享本进程的
fontconfig 配置，WM 环境缺中文字体时（典型场景：WSLg —— 它的 weston 跑在另一个发行版里且以
root 身份，看不到用户级配置）中文标题会显示成方块，所以直接用英文，界面内部仍是中文。

弹窗同理处理，不靠系统有没有中文字体：

| 部分 | 处理 |
|------|------|
| 弹窗标题（WM 绘制） | 全部用 ASCII：`Notice` / `Error` / `Select Private Key File` / `Select Log Directory` |
| 弹窗正文与按钮 | Tk 原生弹窗默认用 `TkCaptionFont` / `TkDefaultFont` 等系统字体，这里统一改成进程内选中的中文字体（打包版即内置的 Noto Sans Mono CJK SC） |
| Tk 自带文案（文件选择框的 Open / Cancel / File name 等） | 强制 `msgcat` 语言为 `en`，不再随系统 locale 变中文 |

调试时可加 `SERIALTOOL_DEBUG=1`，会打印实际选用的字体；一个中文字体都没命中时会在 stderr 给出警告。

### 终端里的中文（两个版本都支持）

终端网格按**东亚宽度**建模，不再是"一个字符一格"：

| 类型 | 行为 |
|------|------|
| 汉字 / 全角 / emoji | 占 2 格（后半格是占位格，渲染时不输出），列数与真实终端一致 |
| 组合字符 / 零宽字符（变体选择符、ZWJ 等） | 附着到前一个单元格，不占列 |
| 覆盖、退格、擦除（EL/ED） | 跨过双宽字符时整格处理，不会留下"半个汉字" |
| 解码 | 串口 GBK、SSH UTF-8 |

渲染层：

- Linux 版：终端字体优先挑带 CJK 的等宽字体（打包版内置 Noto Sans Mono CJK SC，半角:全角 = 1:2）
- Windows 版：ASCII 用 Consolas，双宽字符单独用中文字体（按顺序找 NSimSun / SimSun / Microsoft YaHei UI /
  Noto Sans SC / MS Gothic…），字号按**实测宽度**换算成"1 个全角 = 2 个半角格"，所以列能对齐；
  找不到中文字体时退回系统字体回退（能显示，但列会错位）

emoji 同样单独配字体（终端字体里没有 emoji 字形，走系统回退时步进也不等于 2 格——实测 12.7px vs 目标 15.4px，
一行多个 emoji 后面就会左漂）：

| 平台 | emoji 字体 | 字号 |
|------|-----------|------|
| Windows | Segoe UI Emoji（找不到就 Segoe UI Symbol / Noto Color Emoji） | 在候选半磅字号里挑步进最接近 2 格的（这台机器是 `\fs16` = 8pt，15.83px） |
| Linux | 优先用系统的彩色 emoji（Noto Color Emoji / Segoe UI Emoji / Twitter Color Emoji / Apple Color Emoji）；系统一个都没有时用**内置的 Noto Emoji**（单色，约 2 MB） | 在 6–48 px 里挑 `measure("😀")` 最接近 2 格的 |

为什么只内置单色版：Noto Color Emoji 是 25 MB 的位图字体，内置后单文件会从 44 MB 涨到 69 MB；
Noto Emoji 只有 2 MB，而且系统装了彩色字体时不会被选中（候选顺序里排在最后）。
两者都是 SIL OFL 1.1，许可文本随字体一起打包。

找不到任何符号字体时退回系统回退：能显示，但列会错位。

已知限制：接收区禁用了输入法，中文请用粘贴发送；ZWJ 组合序列（👨‍👩‍👧）按码点逐个建模，不保证连字。

SSH 一律按 **UTF-8** 收发：Windows 版写 `ssh.exe` 的 stdin 时显式编码成 UTF-8 字节（`Process.StandardInput`
的 StreamWriter 默认用系统编码，中文 Windows 上是 GBK/936，发出去的中文在 UTF-8 服务器上会变乱码），
SSH.NET 路径同样显式写 UTF-8 字节。串口仍是 GBK。

### 屏幕窗口与光标定位

接收区是"回滚区 + 屏幕窗口"：缓冲区只增不减，但 `CUP`(`[r;cH`) / `CUU` / `CUD` 的**行号是相对屏幕窗口**
（最后 50 行）的，不是整个缓冲区——否则缓冲区里攒了几百行历史之后，`printf 'x\033[1;1H'` 会跳到最早那一行，
全屏程序（vim / htop / menuconfig）也会画错位置。

| 序列 | 行为 |
|------|------|
| `[r;cH` / `[r;cf` | 跳到屏幕窗口第 r 行第 c 列（r 超过窗口高度时钳到窗口底） |
| `[nG` | CHA：只改列，行不动（擦当前行用这个，别用 `H`） |
| `[nd` | VPA：只改行（相对屏幕窗口） |
| `[nA` / `[nB` | 上下移动，不越出屏幕窗口 |
| `[2J` | 只清屏幕窗口，**保留回滚区**，光标与 SGR 属性不动 |
| `[3J` | 连回滚区一起清 |
| `[J` / `[K` | 从光标擦到屏幕末尾 / 行尾（跨双宽字符时整格处理） |

### 选中文字与复制

接收区是整块重绘的（每次有数据就换一遍 RTF），所以**选中文字期间、右键菜单打开期间会暂停刷新**：
数据和网格照常接收，只是不往控件上贴，选区不会被冲掉。取消选区 / 关掉菜单后，下一个刷新周期（40 ms）
会把攒下的内容补上。右键菜单里的「复制」和 `Ctrl+C`（有选区时是复制，没有选区时才是发 `0x03`）
都依赖这个。

### 程序员计算器（两个版本都有）

左侧「工具 → 程序员计算器」按钮打开，**嵌在控制区和接收区之间**（不弹窗）：显示时窗口加宽、
接收区整体右移，终端仍是 80 列 × 50 行；再点一次收起。计算器有焦点时按键只进计算器，不会漏到终端。

界面按 Windows 计算器的程序员页排布（`src/Calculator/Views/CalculatorProgrammer*.xaml`），
自上而下：

| 区块 | 内容 |
|------|------|
| 算式 + 主显示 | 上一行是算式，主显示按当前进制 |
| 四进制显示 | HEX / DEC / OCT / BIN 四行同时显示，点哪行就按哪行输入（当前进制有蓝色竖条）；BIN 在 QWORD 下拆成高 32 位 / 低 32 位两行 |
| 分隔线 | 四进制下面一条细线：上面是显示区，下面是操作区 |
| 位宽 | QWORD / DWORD / WORD / BYTE 一行按钮，点击切换；超出位宽的高位在位图里禁用 |
| 位运算 ▼ | 下拉：AND / OR / NOT / NAND / NOR / XOR（原版是带 Flyout 的按钮） |
| 移位 ▼ | 下拉：算术 / 逻辑 / 循环 / 带进位循环，当前方式打勾（原版是 Flyout 里的 RadioButton） |
| 键盘 | 5 列 × 6 行：左列 `A-F`，右列 `÷` `×` `−` `+`，`<<` `>>`、`C` `CE`、`±` `%` `←`，`=` 跨 3 列 |
| 分隔线 + 位图面板 | **钉在面板最底部**：4 行 × 16 位，每 4 位一组，点一下翻转该位 |

细节：

- 位运算 / 移位 / 位宽都按原版做法：**能收起来的就收起来**，面板上只留一行下拉 + 一行位宽按钮
- 键盘按钮高度随面板伸缩（26–42 px）
- **操作区三栏**（位宽按钮 / 位运算 + 移位下拉 / 数字键盘）之间的间距统一（8 px），
  三栏作为一个整体在「四进制下的分隔线」和「位图」之间**垂直居中**，上下留白相等
- **两条分隔线**：四进制下面一条、位图上面一条，上下都至少留 8 px，不会贴着按钮
- 计算器区域和左侧功能区一样带**带标题的外框**（Windows `GroupBox` / Linux `ttk.LabelFrame`，标题「程序员计算器」）；
  里面的面板和位图**无边框**（位按钮只有数字，1 用强调色）
- **外框和左侧功能区纵向对齐**：同一个上边缘、同一个下边缘（Windows 外框高度 = 左侧功能区高度；
  Linux 两者都固定成「各自内容所需的高度」，取同一个值）
- **左侧功能区和计算器区域大小固定**：都只钉在左上角、宽高写死（Linux 按内容高度收口，不会留大片空白），
  窗口拉宽拉高时只有接收区跟着伸缩，这两块不会跟着变，里面的元素也就不会散开
  （键盘按钮高度封顶 42 px、三栏间距固定）
- 面板内**所有区块左右边缘对齐**：算式 / 主显示、四进制行、位宽按钮、位运算 + 移位下拉、键盘、分隔线、位图
  都是同一条左边缘和同一条右边缘（Windows 内容区 8 → 320，Linux 面板内边距 6 px）
- 位按钮用等宽粗体大字（Windows 12 pt / Linux 12 px），整块位图和上面各区块同宽
- 组号（60/56/…/0）标在**它对应的那一位**（该组最低位）的正下方，不是组中间
- 四进制数值字号**按行自适应**：HEX / DEC / OCT 用大字号；BIN 在 QWORD 下有 64 位，
  挤在一行字太小，所以**均分成两行**（高 32 位 / 低 32 位，补足到 64 位后各 32 个字符），字号和其它行一样大
- 主显示默认 16 pt，内容太长时（例如当前进制是二进制、值有 64 位）**自动逐级缩小**，保证不截断
- 面板宽度约 340 px（Windows 分组框 334 px、内部面板 328 px / Linux 分组框 343 px、内部面板 327 px），
  高度和左侧功能区一样；显示计算器时窗口只加宽这么多

没有历史记录面板和记忆（M）功能；括号（表达式栈）不支持。

语义（两个版本共用同一套规则，用 264 条命令的脚本逐条比对过）：

- 数值按位宽存**无符号**；DEC 按位宽做二补码**有符号**显示，HEX 大写无前导零，OCT / BIN 无符号
- 输入位数溢出时**拒绝**该数字（与 Windows 计算器一致）
- 除零报「除数不能为零」并进入错误态，按任意键清除
- 除法 / 取模按有符号、截断向零
- `<<` `>>` 按所选移位方式执行
- `=` 不重复上一次运算；`C` 全部清除，`CE` 只清当前输入（和原版一样是两个独立按钮）

键盘：数字 / `A-F`、`+ - * / %`、`& | ^ ~`、`<` `>`、`=`、回车、Backspace、Delete、Esc。

### NES 模拟器（Try it !）

左侧「工具 → Try it !」按钮打开，**嵌在控制区和接收区之间**（和计算器同一个位置，两者可以同时开着），
再点一次收起。模拟器有焦点时按键只进手柄，不会漏到终端。

| 项 | 说明 |
|------|------|
| ROM | 内置一个演示 ROM（色带背景 + 8 个精灵 + 方波旋律），也可以「打开 ROM」加载自己的 `.nes` 文件；**不内置任何商业 ROM** |
| 本地 ROM | 程序目录（或当前目录）下放了 `mario.nes` 时，打开面板会**优先加载它**，找不到才用内置演示 ROM；文件只在本地读，不进仓库、不进 exe |
| mapper | 实测过 NROM(0) / MMC1(1) / UxROM(2) / CNROM(3) / MMC3(4)；Windows 版还能用 NesCore 自带的其它 mapper |
| 画面 | 256×240，最近邻放大 2 倍 |
| 声音 | 2A03 APU（方波 ×2 / 三角波 / 噪声 / DMC），「静音」按钮一键关掉 |
| 手柄 | 画面下方**始终显示当前按键映射**；默认 方向键 = 十字键，`X` = A，`Z` = B，`Enter` = Start，`Shift` = Select |

按键映射可以改：点「按键设置」打开对话框，8 个动作（A / B / Select / Start / 上 / 下 / 左 / 右）各一行，
点「修改」后按下手柄要用的键即可（`Esc` 取消）。新键如果已经被别的动作占着，两个动作自动对调，
不会撞键；「恢复默认」一键还原。映射只在本次运行内有效（不写配置文件）。

想把**自己的 ROM 直接编译进 exe**：`python3 tools/embed_rom.py 你的ROM.nes 输出目录` 会生成要替换的常量文本，
把 `rom_cs.txt` 贴进 `NesPanel.cs` 的 `DemoRomBase64`、把 `rom_py.txt` 贴进 `linux/serial_tool.py` 的
`NES_DEMO_ROM_B64`，再重新编译即可。注意内嵌的 ROM 会跟着 exe 一起走，公开发布前请确认授权允许再分发。

两个平台的内核不同：

- **Windows**：直接复用开源的 [EmuNes](https://github.com/colinvella/EmuNes) 的 `NesCore`（MIT 许可），
  源码放在 `nescore/`（已从 C# 6 降到 C# 5，好让 `build.bat` 用系统自带的 csc 编译），许可证文本一并保留。
  音频输出没有用 NesCore 原本依赖的 NAudio，改成自己用 Win32 `waveOut` 直接播。
  顺手修了 NesCore 的一个 MMC3 缺陷：上电时 CHR bank 寄存器没初始化，游戏在第一次写 `$8000` 之前
  整个 `$0000-$1FFF` 都映射到 CHR 的第 0 个 1K bank，画面是一片错位的图块。
- **Linux**：`linux/serial_tool.py` 里自带一套纯标准库实现（CPU / PPU / APU / mapper），
  不引入任何第三方依赖，单文件体积不变。

已知限制：

- MMC3 的 IRQ / A12 时序是近似实现，blargg 的 `mmc3_1` / `mmc3_5` 这类专门折腾时序的测试 ROM 过不了
  （Windows 版停在 `Failed #2`，Linux 版停在 `Failed #3`）；普通 MMC3 游戏不受影响
- Linux 版是纯 Python，大约 30 fps（Windows 版 60 fps）；声音按实际帧率重采样，
  和画面一起慢但不会断断续续
- Linux 版的声音走系统自带的 `aplay` / `paplay` / `ffplay`，三个都没有时静音运行
- Linux 版只实现了上面这 5 种 mapper，其它 mapper 的 ROM 会加载失败；
  Windows 版直接用 NesCore 自带的 mapper 表，覆盖面更广（未实测）

### 设备信息（USB / PCIe）

左侧「工具」组里有**「USB 设备信息」和「PCIe 设备信息」两个按钮**：点哪个就以哪个模式打开面板
（**嵌在控制区和接收区之间**，和计算器 / NES 同一个位置，可以同时开着），再点一次当前那个就收起，
点另一个只换模式、不重新扫描。面板有焦点时按键归面板，不会漏到终端。

上面是树，下面是当前节点的详情，「复制」把详情放进剪贴板。
详情框高度跟着内容走：正好放下当前节点的键值行，**不折行**、末尾不留空白行；
内容太长时给树留最小高度，详情自己出滚动条（横向、纵向都有，长行不会被截断）。

**Windows** 分两级：

| 按钮 | 权限 | 内容 |
|------|------|------|
| 刷新 | 免管理员 | SetupAPI 枚举 `USBROOT` / `USB` 两个枚举器，按父设备实例 ID 串成拓扑（根 hub → hub → 复合设备 → 接口）；PCIe 用 `PCI` 枚举器，读名称 / 厂商 / 服务 / 驱动 / 位置 / VEN:DEV，并从 `DEVPKEY_PciDevice_CurrentLinkSpeed` / `CurrentLinkWidth` / `MaxLinkSpeed` / `MaxLinkWidth` 拿链路状态（例如 NVMe 读到 `Gen4 x4`）。不读配置空间、不装驱动 |
| 深度扫描 | 一般不需要 | 直接对主机控制器和每个 hub 下发 `usbioctl.h` 的 IOCTL（`GET_ROOT_HUB_NAME` / `GET_NODE_INFORMATION` / `GET_NODE_CONNECTION_INFORMATION_EX` + `_V2` / `GET_DESCRIPTOR_FROM_NODE_CONNECTION` / `GET_NODE_CONNECTION_NAME` / `GET_NODE_CONNECTION_DRIVERKEY_NAME` / `GET_HUB_CAPABILITIES_EX` / `GET_HUB_INFORMATION_EX` / `GET_PORT_CONNECTOR_PROPERTIES`），拿到 USBView 那一层的东西：每个端口的连接状态、协商速度、设备地址、是否 hub、供电方式、连接器（能不能认出 Type-C），以及设备 / 配置 / 接口 / 端点 / 字符串 / BOS 描述符 |

关于权限：实测 Windows 11 上**普通用户就能完成深度扫描**（hub 和主机控制器的设备对象允许 `GENERIC_WRITE`）。
只有真的被拒绝访问（`CreateFile` 返回 5）时，程序才会拉起一个提权子进程（`CharlesToolBox.exe --usb-deep-scan <输出文件>`）
重跑一遍，结果靠文本序列化回传；UAC 弹窗上点取消就只提示、不扫。

**Linux** 直接读 sysfs（`/sys/bus/usb`、`/sys/bus/pci`）：不需要 root，也不需要 `lsusb` / `lspci`；
系统里装了 hwdata（`usb.ids` / `pci.ids`）时用来补厂商和设备名，没有就只显示 ID。
Linux 版没有"深度扫描"按钮——sysfs 里已经是完整拓扑了。面板内容长度不固定，所以它不参与
左侧功能区 / 计算器 / NES 那套"按内容收口"的高度计算，只跟随它们的高度。

如实说明（避免看到奇怪的值以为程序错了）：

- `V2 连接标志` 是驱动对**这条连接**的报告。实测一个纯 USB 2.0 的 hub（`bcdUSB 02.10`）也会被标成
  "支持 SuperSpeed 或更高"，所以面板原样列出并附上原始十六进制值，不替驱动做判断；速度只按
  "正在以 SuperSpeed / SuperSpeedPlus 运行"那两位**向上**修正。
- BOS 里的 `bDevCapabilityType` 只解码查证过的取值（0x01 Wireless、0x02 USB 2.0 扩展、0x03 SuperSpeed USB、
  0x04 Container ID、0x05 Platform、0x0A SuperSpeedPlus），其余一律标"未知能力"并保留原始字节。

### 复制 / 粘贴

主显示和 HEX / DEC / OCT / BIN 四行都支持**右键 → 复制 / 粘贴**，`Ctrl+C` / `Ctrl+V` 作用于**当前进制**：

- 复制：把该进制下的数值（主显示 = 当前进制）原样放进剪贴板，例如 `255` 在 HEX 行是 `FF`、BIN 行是 `11111111`；
  BIN 行虽然在界面上分成两行，复制出来的仍是**一整串、不带前导零**的原文
- 粘贴：把剪贴板文本按**该行的进制**解析后替换当前输入
  - 允许前后空白；十进制可带 `+` / `-`（其它进制带正负号会被拒绝）
  - 出现非法字符、或数值超出当前位宽时**整体拒绝**，状态不变（和"输入溢出就拒绝"一致）
  - 粘贴后 `Typing = false`，接着按数字键会重新开始输入



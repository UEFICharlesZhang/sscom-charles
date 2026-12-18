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

## 下载

| 平台 | 文件 | 说明 |
|------|------|------|
| Windows | `CharlesTool-<版本号>.exe` | 单文件，约 850 KB，无需安装 .NET SDK（Windows 10/11 自带 .NET Framework 4.x），可任意改名 |
| Linux | `serial-tool-<版本号>-linux-x86_64` | 单文件，约 45 MB，**不需要装 Python**，glibc >= 2.14（CentOS 7 / Ubuntu 16.04 及以上） |

### Linux 用法

```bash
chmod +x serial-tool-*-linux-x86_64
./serial-tool-*-linux-x86_64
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

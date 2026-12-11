## 发布内容

1. 串口可以工作
2. SSH 可以工作，支持硬件密钥（sk-）、ProxyJump、`~/.ssh/config` 别名
3. 支持终端模式操作（ANSI 颜色 / 光标定位 / OSC）
4. 支持高精度时间戳和绝对时间戳
5. 日志记录、HEX 显示、复制粘贴
6. **新增 Linux 版**：功能与 Windows 版一致，零第三方依赖

## 下载

| 平台 | 文件 | 说明 |
|------|------|------|
| Windows | `CharlesTool-<版本号>.exe` | 单文件，约 850 KB，无需安装 .NET SDK（Windows 10/11 自带 .NET Framework 4.x），可任意改名 |
| Linux | `serial-tool-<版本号>-linux-x86_64` | 单文件，约 44 MB，**不需要装 Python**，glibc >= 2.14（CentOS 7 / Ubuntu 16.04 及以上） |

### Linux 用法

```bash
chmod +x serial-tool-*-linux-x86_64
./serial-tool-*-linux-x86_64
```

- 需要图形环境（`$DISPLAY` 或 `$WAYLAND_DISPLAY`）
- 串口需要用户属于 `dialout` 组：`sudo usermod -aG dialout $USER`（重新登录生效）
- 内置思源黑体等宽版（Noto Sans Mono CJK SC，SIL OFL 1.1），系统没有中文字体也不会出现方块
- 首次运行会把字体安装到 `~/.local/share/serial-tool/fonts` 并写用户级 fontconfig 配置；
  设 `SERIALTOOL_NO_FONT_INSTALL=1` 可跳过，删除该目录与
  `~/.config/fontconfig/conf.d/50-serial-tool.conf` 即可撤销

### 可选环境变量

| 变量 | 作用 |
|------|------|
| `SERIALTOOL_DEBUG=1` | 打印实际选用的界面/终端字体 |
| `SERIALTOOL_NO_FONT_INSTALL=1` | 不做内置字体的持久化安装 |

### 窗口标题与弹窗

标题固定为纯 ASCII 的 `Charles Serial Tool`。标题栏由窗口管理器绘制、不共享本进程的 fontconfig
配置，WM 环境缺中文字体时中文标题会显示成方块，所以直接用英文，界面内部仍是中文。

弹窗不再依赖系统字体：

- 弹窗标题（WM 绘制）全部用 ASCII：`Notice` / `Error` / `Select Private Key File` / `Select Log Directory`
- 弹窗正文与按钮：Tk 原生弹窗默认用 `TkCaptionFont` / `TkDefaultFont` 等系统字体，现统一改成
  进程内选中的中文字体（打包版即内置的 Noto Sans Mono CJK SC）
- Tk 自带文案（文件选择框的 Open / Cancel / File name 等）强制 `msgcat` 语言为 `en`


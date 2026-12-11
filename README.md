# Charles 的串口调试小助手

[![Build](https://github.com/UEFICharlesZhang/sscom-charles/actions/workflows/build.yml/badge.svg)](https://github.com/UEFICharlesZhang/sscom-charles/actions/workflows/build.yml)

Windows 串口 + SSH 二合一终端工具。

## 功能

- **串口**：COM 口连接、波特率/数据位/停止位/校验/流控、DTR/RTS
- **SSH**：系统 ssh.exe 引擎（FIDO 硬件密钥 sk-、ProxyJump、~/.ssh/config 别名、agent）
  + SSH.NET 密码认证（内嵌资源，无需外部 dll）
- **终端**：网格渲染（颜色/光标定位/ANSI/OSC）、全键盘交互（功能键/方向键/Ctrl 组合）、
  HEX 显示、时间戳（行首，绝对/高精度两种格式）
- **日志**：勾选即记、保存目录可选、连接成功自动回写 ~/.ssh/config
- 单文件 exe（SSH.NET 库嵌入资源），像素马里奥图标

## 编译

环境要求：Windows 10/11（自带 .NET Framework 4.x），无需安装任何 SDK。

也可直接下载 [Releases](https://github.com/UEFICharlesZhang/sscom-charles/releases) 中的 exe，无需自行编译。

```
build.bat
```

产物：`CharlesTool.exe`（约 850 KB，无外部依赖，可任意改名，如 `串口调试助手.exe`）

## 文件说明

| 文件 | 说明 |
|------|------|
| `MainForm.cs` | 全部源码（MainForm 界面逻辑 + TermScreen 终端模型 + Program 入口） |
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

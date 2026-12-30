# BARAM MCP

本地 stdio MCP 服务，用于读取 BARAM / OpenFOAM 单区域 CFD 工程。可以查看当前计算步、分辨继承日志、检查续算衔接，并从原始力和力矩复核气动力系数。默认绑定一个目录，基础功能仅依赖 Python 标准库。

这是独立开发的工具。BARAM、OpenFOAM 和 Microsoft MPI 均由使用者自行安装。仓库不包含求解器、商业软件组件或用户工程。

## 快速开始

使用 Python 3.10 或更新版本，在仓库根目录执行以下命令。示例创建临时的合成算例，执行 MCP 握手、工具枚举和状态查询，退出时清理临时目录。

```sh
python examples/smoke.py
python -m unittest discover -s tests -v
```

从本地源码安装后，可在其他目录运行 `baram-mcp` 或 `python -m baram_mcp`。已有 setuptools 77 及以上版本和 wheel 的离线环境也可以给安装命令加上 `--no-build-isolation --no-index`。

```sh
python -m pip install .
baram-mcp --version
```

启动服务时，`--case` 必须指向绝对路径。BARAM 的 `.bf` 是工程目录，指定其根目录即可。导出的 OpenFOAM 算例可以直接指定包含 `system/controlDict` 的目录。服务会等待 MCP 客户端通过标准输入发送请求，正常运行期间不会弹出控制窗口。

```powershell
python -m baram_mcp --case "D:\CFD\example.bf"
```

## 配置客户端

安装后，将下面的示例加入支持 stdio 的 MCP 客户端。请替换 Python 解释器与工程路径。Windows 路径在 JSON 字符串中使用双反斜杠。

```json
{
  "mcpServers": {
    "baram": {
      "command": "D:\\venv\\Scripts\\python.exe",
      "args": ["-m", "baram_mcp", "--case", "D:\\CFD\\example.bf"]
    }
  }
}
```

优先调用 `case_status` 与 `run_progress`。确认记录归属后，使用 `force_history` 查看最近 20 步的波动，必要时调用 `restart_audit` 和 `crosscheck_loads` 对照原始证据。

| 基础工具 | 读取内容 |
| --- | --- |
| `case_status` | 应用名称、网格文件、分区数量、时间目录和初场 |
| `mesh_quality` | checkMesh 记录的网格规模、非正交角、偏斜度、检查失败数和日志归属 |
| `mesh_patches` | 单区域 ASCII 边界名称、类型和面数 |
| `case_settings` | 显式求解设置、残差阈值、物性和参考量 |
| `run_progress` | 日志中的起点、最后完整步、连续性误差、异常和结束状态 |
| `solver_residuals` | 日志和 solverInfo 中的方程残差及迭代数 |
| `force_coeffs` | 各段系数文件的最后完整行与短窗口极差 |
| `force_history` | 参考量一致且步序连续的监测段、续算增量和波动 |
| `iteration_windows` | 相邻窗口的系数均值、漂移和波动，以及逐步首次初始残差的 P90 与峰值 |
| `restart_audit` | 日志路径、分区、保存步、监测器和场文件结构 |
| `crosscheck_loads` | 总力、总矩投影，及其与 Cd、Cl、CmPitch 的差异 |

`force_history` 和 `iteration_windows` 支持可选参数 `window` 和 `monitor`。其余基础工具无需参数。工具调用不能指定其他文件路径。

### 核对网格和迭代趋势

1. 调用 `mesh_quality`。工具读取算例目录下唯一的 `log.checkMesh` 或 `checkMesh.log`，上限为 2 MiB。`finished` 要求单区域、串行、单时间段，日志中有 `Mesh OK` 和 `End`，且常量网格文件存在、非空、未晚于日志。`history` 表示路径不符，`stale` 表示网格或检查字典更新过。该工具不运行 checkMesh，也无法据此确认边界层分辨率或网格无关性。
2. 调用 `run_progress` 核对日志归属和完整步。`force_history` 的窗口长度为 2 到 200，默认 20。它可显示逐步记录及续算分段原因。
3. 调用 `iteration_windows`，例如传入 `{"window": 20, "monitor": "wing"}`。窗口长度为 2 到 100，默认 20。每个监测段需要连续 40 步才能比较两个 20 步窗口。`delta` 为后窗均值减前窗均值，`absolute_drift` 是其绝对值，`peak_to_peak` 为后窗极差。支持有符号或过零的系数，不使用固定收敛阈值。
4. 同一工具另列最近一个窗口的残差。逐步取每个场第一次求解的初始残差，按从小到大第 ⌈0.9 × 窗口长度⌉ 项计算 P90。只统计每步都出现的场，跳过未完成步。查看 `log_status`、`warnings` 与 `same_end_step`，确认记录可比。步号相同仍需核对运行来源及工况。

## Windows 原生读取与诊断

在命令或配置的参数末尾，按需启用以下选项。

| 选项 | 可用工具 | 前提 |
| --- | --- | --- |
| `--native` | `native_project` | Windows x64，BARAM 26.3.0，包含 configuration.h5 的 .bf 目录 |
| `--native` | `field_summary` | 同一安装环境，已导出的分区场及 case.foam |
| `--diagnostics` | `solver_probe` | Windows 上的 BARAM 26.3.0 和 Microsoft MPI |

`native_project` 复制已保存的 HDF5 到临时目录，再通过本机 FileDB 读取。仅对可信工程启用原生读取。`field_summary` 使用本机 VTK 读取速度、压力等内部场的范围，可选正整数 `step`。省略步号时要求各分区最新保存步相同。当前适配连续编号的分区、label32/scalar64 和 U、p、p_rgh、k、omega 场。单个工程的扫描上限为 2 GiB 和 30,000 个目录项。

`solver_probe` 在调用时分别执行求解器帮助、MPI 帮助和 MPI 单进程求解器帮助，记录各项退出状态。它不会提交真实计算。默认检测路径为 `C:\Program Files\BARAM` 与 `C:\Program Files\Microsoft MPI\Bin`。遇到 Windows 623 时，可比较诊断输出中的 `image`、`host_aslr` 和 `checks`。本工具不修改操作系统策略或安装文件。

## 结果解释与限制

- 基础解析仅读取字典中的显式值，跳过预处理指令、变量及不支持的结构。字典解析警告会体现在返回值中。
- 进度工具读取 `stdout.log` 或由 `controlDict` 中显式 `application` 指定的 `log.<求解器名>`，另查 `stderr.log`。两个候选同时存在时返回 `ambiguous`。只接受由英文字母开头，后接字母、数字、下划线或正负号的短名称。日志优先按 UTF-8 解码，Windows 上解码失败时再使用系统 ANSI 编码。复制工程后，原日志的 Case 路径可能与当前目录不同。此时 `history` 表示历史记录。日志本身不能确认进程是否存活。
- 严格续算核验适用于单次、稳态、整数步长为 1、输出完整的 BARAM 日志。它要求两个日志文件、solverInfo、力系数监测和 U、p、p_rgh、T、nut、k、omega 的分区保存记录。其他格式可能无法通过严格检查，仍可分别查看状态与残差。
- 载荷复核适用于定密度、单一 forceCoeffs 监测器和对应的 `<名称>_forces` 监测器，系数列需依次为 Cd、Cl 和 CmPitch。归一化和投影一致只说明记录相符。仍应单独检查残差、气动力波动与网格敏感性。
- 服务使用换行分隔的 JSON-RPC，单请求不超过 64 KiB。只在可信机器上绑定所需目录。MCP 的响应会包含工程设置、检测到的名称和计算结果，连接外部客户端前请确认数据共享范围。

## 可选的常驻计算接口

默认只读。指定 `--resident-root` 后，客户端可以向一个已由使用者启动的本机宿主提交有限的数值参数。宿主使用独立实例和固定回调，MCP 退出后仍能处理已接受的请求。该接口不注册系统服务、登录启动项或监听端口。

1. 为同一操作系统用户创建一个仅自己可写的本机专用空目录，与 `--case` 工程目录互不包含。目录中的心跳和锁用于协调任务，不能替代操作系统权限控制。
2. 在受信任的本机程序中注册固定回调并运行 `ResidentHost.serve()`。回调由使用者在本机编写，负责独立算例、求解器调用、输出核验和停止处理。宿主在接收请求前固定回调，MCP 请求无法指定程序、模块、命令或目录。
3. 在客户端启动参数末尾追加 `--resident-root D:\CFD\mailbox`。先调用 `resident_status`，确认 `ready=true` 后再提交。只读查询不会启动宿主。
4. 将提交结果中的 `request_id` 保存在本地。使用 `resident_result` 跨会话查询。同一时刻只能有一个批次，单个编号由 24 个小写十六进制字符组成。

| 工具 | 参数和行为 |
| --- | --- |
| `resident_status` | 无参数。检查协议版本、最近心跳、宿主锁与单个请求槽 |
| `resident_submit` | 例如 `{"angles":[0,3],"speeds":[10,20],"confirm":true}`，仅表示已放入请求槽 |
| `resident_result` | 传入 `request_id`，返回回执阶段、计算步及可用的系数摘要 |
| `resident_cancel` | 传入当前 `request_id` 与 `confirm=true`，发出协作停止请求，需复查最终回执 |

协议 v1 按速度和角度的笛卡尔积顺序处理。角度范围 −10 至 15°，速度范围 5 至 40 m/s，各列表内不允许重复，最多三位小数，每批最多 12 点。旧会话、过期或重复请求会被拒绝。宿主与工程的对应关系由使用者在本机配置，客户端的 `--case` 只用于只读工具。

以下代码展示固定回调签名。请先把函数体替换为本地受信任的求解流程，再启动宿主。未接入的示例会返回 `needs_review`，不会伪造成功结果。

```python
from pathlib import Path
from baram_mcp.resident import ResidentHost

def solve_point(angle, speed, cancelled):
    # 定期调用 cancelled()。返回 True 时保存退出，等待实际进程结束。
    # 完成后返回字典，只有 ok 和 solver_converged 均为 True 才进入下一点。
    # 可选返回 last_step 及 coefficients 字典（Cl、Cd、CmPitch）。
    raise NotImplementedError("请在这里接入固定本机求解流程")

if __name__ == "__main__":
    ResidentHost(Path(r"D:\CFD\mailbox"), solve_point).serve()
```

`serve(stop=event)` 接受 `threading.Event` 实例。停止时设置该事件，宿主通过回调的 `cancelled()` 发出协作停止信号。若回调不检查该信号，宿主将等待回调返回。宿主异常退出后不会自动重放任务。

### 宿主健康状态与可选的异常恢复

`resident_status` 的 `phase` 表示最后记录的阶段，`health` 区分尚未启动（`not_started`）、在线（`online`）、心跳过期（`stale`）、未确认锁归属（`unowned`）、已退出（`offline`）与记录无效（`invalid`）。宿主每 10 秒尝试刷新心跳，超过 35 秒未刷新时拒绝新请求。Windows 遇到短暂文件共享冲突会有限重试，仍未写入的定时心跳计入 `heartbeat_delays`。状态切换写入失败会报错。

若需空闲异常退出后的自动恢复，可以在上例中保留模块顶层的 `solve_point` 定义，将启动部分换成以下代码。

```python
from baram_mcp.supervisor import ResidentSupervisor

if __name__ == "__main__":
    ResidentSupervisor(Path(r"D:\CFD\mailbox"), solve_point).serve()
```

监督进程使用 Python 的 `spawn` 方式，回调必须可在子进程中导入。仅当自有子进程异常退出、上次心跳仍有效且空闲、回执可核实并且没有待处理请求时，才分别等待 1、5、15 秒重试，每次 `serve` 最多重试三次。心跳超时不会触发强杀或重复计算。监督进程本身需要保持运行。该接口不设置登录自启。下面的预制工况示例支持 `--supervise`。

## Windows 预制工况自动批算

仓库的 [examples/prepared_host.py](examples/prepared_host.py) 给出了完整求解回调。仅处理用户已在本机准备、审核并固定摘要的工况，未提供的参数组合不会启动求解。适用范围为 BARAM 26.3.0、buoyantSimpleNFoam、2 至 8 分区、单区域、定密度、稳态、零步初始场、单组 forces 和 forceCoeffs 及 solverInfo。每个工况要有独立网格及 U、p、p_rgh、T、nut、k、omega 等初场。

1. 将可信的 OpenFOAM 工况目录按 `a<角度>_v<速度>` 命名，例如 `a-2_v10` 和 `a0_v10`。输入目录只放这些工况。请自行确认边界、湍流初值和力系数参考量。求解字典和原生软件可调用外部组件，只在自己的可信输入上运行。
2. 创建互相独立、只允许自己写入的本机输入、输出、通信目录。以下命令从源码仓库根目录运行，示例脚本不随 wheel 安装。
3. 执行检查并保存末行摘要。输入内容更改后，重新检查并核准摘要。

~~~powershell
python -m examples.prepared_host --inputs D:/CFD/inputs --inspect
python -m examples.prepared_host --inputs D:/CFD/inputs --sha256 "替换为已核准的摘要" --output D:/CFD/results --resident-root D:/CFD/mailbox
~~~

如需监督模式，在第二条命令末尾加上 `--supervise`。此参数不能与 `--inspect` 同用。每个工况的并行进程数取自已核准的 `system/decomposeParDict`。分区目录必须从 `processor0` 开始连续编号，且数量与 `numberOfSubdomains` 一致。客户端无法指定进程数或更换求解器。

客户端与宿主使用相同的通信目录。宿主串行创建独立副本并运行固定的 MS-MPI 命令，核对进程退出、日志、保存步、分区和载荷。未收敛或校验失败时停止后续点。协作停止通过 controlDict 中的 writeNow 请求完成。宿主不设置登录自启。公开版不含任何用户工程、项目专有阈值清单或自动修改系统设置的脚本。

## 许可证

本项目代码采用 [Apache License 2.0](LICENSE)（SPDX `Apache-2.0`）。外部求解器、原生运行环境与第三方组件遵循各自的许可证。

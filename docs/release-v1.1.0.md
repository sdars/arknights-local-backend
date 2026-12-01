# v1.1.0

自 `v1.0.0` 以来的 14 个提交，重点是把基建链路补完整，并补上不依赖截图的客户端状态读取。

## 基建

- 完成 `/building/*` 服务路由：清理、建造、升级、降级、进驻、换班、制造、贸易、会客、训练、加工、宿舍、回收、线索与访问。
- 修复每日重置风暴、负 buff 速度、制造产出回收、周期同步全量回显等问题。
- 新账号初始化完整基建布局；生产配方需要已进驻干员。
- 管理后台新增基建管理面板；新增全部 `/building/*` 路由的冒烟测试。

## 工具与文档

- `scripts/state_view.py`：从 `/account/syncData` 与 `request_logs` 读取页面推测、账号和基建状态，不调用 adb，不截图。
- `scripts/archive_crypt.py`：AES-256-GCM + PBKDF2 的大归档加密工具。
- `docs/工作树与归档清单.md`：记录分支归属、工作树差异、加密归档内容与本地保留项。

## 维护

- 删除已完全合入 `main` 的 `master` 分支，后续只保留 `main`。
- 加密归档 `ark-local-private-v1.1.0.tar.zst.enc` 作为 Release asset 提供；口令不写入仓库。

## 验证

- `python3 -m py_compile scripts/state_view.py scripts/archive_crypt.py`
- `python3 scripts/state_view.py --token lab_manual_token`
- `python3 scripts/archive_crypt.py encrypt/decrypt` 往返校验


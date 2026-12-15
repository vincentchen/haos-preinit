# haos-preinit

在 GitHub Actions 中拉取 Home Assistant OS (HAOS) qcow2 镜像，启动 QEMU 完成首次初始化，优雅关机后压缩并导出为 artifact。

## 使用

1. 打开 Actions 页面，选择 **Preinit HAOS qcow2**。
2. 点击 **Run workflow**。
3. 运行结束后下载 artifact `haos-preinit-image`（`haos-preinit.qcow2`）。

## 说明

- HAOS 版本在 `.github/workflows/preinit-haos.yml` 的 `HA_VERSION` 中修改。
- GitHub 托管 runner 无 KVM，QEMU 会回退到 TCG 软件模拟，启动较慢，整体耗时可能 15–40 分钟。

# haos-preinit

在 GitHub Actions 中拉取 Home Assistant OS (HAOS) qcow2 镜像，启动 QEMU 完成首次初始化，优雅关机后压缩并导出为 artifact。

## 使用

1. 打开 Actions 页面，选择 **Preinit HAOS qcow2**。
2. 点击 **Run workflow**。
3. 运行结束后下载 artifact `haos-preinit-image`（`haos-preinit.qcow2`）。

就绪判定使用 Home Assistant Core 的真实 API：`GET :8123/api/` 返回 `401 {"message":"API running."}`。仅 8123 有响应是不够的——Core 镜像尚未启动时，Supervisor 会用 `landingpage` 占位容器占用该端口。

## 说明

- HAOS 版本在 `.github/workflows/preinit-haos.yml` 的 `HA_VERSION` 中修改（当前为 `18.4`，即 x86_64/OVA 的最新正式版）。
- 注意：HAOS 18.5 是仅面向 Raspberry Pi / Yellow 的安全更新，没有 x86_64 的 qcow2/OVA 构建，因此 x86 平台请使用 18.4。
- GitHub 托管 runner 无 KVM，QEMU 会回退到 TCG 软件模拟，启动较慢，整体耗时可能 15–40 分钟。

## 预构建镜像（Release）

已完成首次初始化的镜像发布在 Releases：

- [v18.4-preinit-2026.12.16](https://github.com/vincentchen/haos-preinit/releases/tag/v18.4-preinit-2026.12.16)
  - `haos-preinit.qcow2`（约 828 MiB，虚拟容量 32 GiB）
  - `haos-preinit.qcow2.sha256`

导入 Proxmox VE：

```bash
qm create 100 --name haos --machine q35 --bios ovmf --cores 2 --memory 4096 \
  --scsihw virtio-scsi-pci --net0 virtio,bridge=vmbr0 --ostype l26
qm set 100 --efidisk0 local-lvm:0,efitype=4m,pre-enrolled-keys=0
qm importdisk 100 haos-preinit.qcow2 local-lvm
qm set 100 --scsi0 local-lvm:vm-100-disk-0 --boot order=scsi0
qm start 100
```

# 新用户引导回归

这个隔离测试使用模拟用户和模拟保存接口，不连接业务服务器。需要 Python Playwright、已安装的 Chromium 和管理后台构建产物；在仓库根目录先执行 `pnpm turbo run build --filter=admin`。

在仓库根目录启动页面：

```sh
pnpm --dir apps/web exec vite --config tests/onboarding-browser/vite.config.mjs --host 127.0.0.1 --port 41681 --strictPort
```

在另一个终端运行：

```sh
python apps/web/tests/onboarding-browser/test_onboarding.py
```

若 Chromium 不在 Playwright 的默认位置，可用 `GONGCHENG_CHROMIUM_PATH` 指定可执行文件。测试结束后停止 Vite。

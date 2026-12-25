# Audit Harness 本地工作台

React + TypeScript + Vite 前端，两个页面分别是任务列表和任务详情。详情在同一地址展示审计中与已结束状态，数据来自现有本地 API，不包含演示任务。

## 构建

使用满足当前 Vite 要求的 Node.js 和 npm，在本目录执行：

```bash
npm ci
npm test
npm run build
```

依赖版本固定在 package-lock.json。本次验证使用 Node.js 26.7.0、React 19.3.1 和 Vite 8.3.7。构建结果位于 app/web/static，需随 Python 安装包一起交付，普通使用者不需要 Node.js。

开发时可以运行 `npm run dev`，固定监听 127.0.0.1:5173，代理本机 8000 端口。代理只转换这个受控开发来源的会话请求，不放宽后端生产来源校验。完整安装与会话验证以 Python 服务提供的同源页面为准；也可通过 `npm run build -- --watch` 重建并刷新后端页面。

## 页面与测试

- `/ui`：项目和状态筛选、任务列表和分页。
- `/ui/audits/<id>`：阶段、步骤、事件、结果、报告、证据和取消。
- `npm test`：受控请求、轮询生命周期和结果展示等定向检查。
- 浏览器验证由仓库的 scripts/verify_workbench_topic10.py 组织，Chrome 检查页面；真实流程仅创建一个小样例任务。

页面不直接保存长期凭证，不从本机路径读取报告，不调用模型，也不自行计算门禁。完整报告使用禁止原生 HTML 的 Markdown 渲染，外部图片不自动加载。

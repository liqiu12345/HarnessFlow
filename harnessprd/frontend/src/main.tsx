/**
 * 前端入口：挂载 React 根节点并声明路由。
 *
 * 路由说明：
 * - /             → 旧版 App（V1 对照，无需登录）
 * - /v2/login     → V2 登录
 * - /v2/register  → V2 注册
 * - /v2           → V2 新建方案（需登录）
 * - /v2/list      → 方案列表（需登录）
 * - /v2/:id       → V2 打开已有方案（需登录）
 */
import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter, Routes, Route } from 'react-router-dom'
import App from './App.tsx' // 旧版主界面（对照学习）
import AppV2 from './AppV2.tsx' // 当前主流程总控
import SessionList from './components/SessionList.tsx' // 方案列表页
import AuthPages from './components/v2/AuthPages.tsx'
import AuthGate from './components/v2/AuthGate.tsx'
import './index.css' // 全局样式

// 在 index.html 的 #root 上创建 React 18 根
ReactDOM.createRoot(document.getElementById('root')!).render(
  // StrictMode：开发期双调用 effect，帮助发现副作用问题
  <React.StrictMode>
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<App />} />
        <Route path="/v2/login" element={<AuthPages mode="login" />} />
        <Route path="/v2/register" element={<AuthPages mode="register" />} />
        <Route
          path="/v2"
          element={
            <AuthGate>
              <AppV2 />
            </AuthGate>
          }
        />
        <Route
          path="/v2/list"
          element={
            <AuthGate>
              <SessionList />
            </AuthGate>
          }
        />
        {/* :id 与 AppV2 内 useParams 对应，用于 loadSession */}
        <Route
          path="/v2/:id"
          element={
            <AuthGate>
              <AppV2 />
            </AuthGate>
          }
        />
      </Routes>
    </BrowserRouter>
  </React.StrictMode>,
)

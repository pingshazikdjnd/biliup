'use client'

import { useEffect, useState, useRef } from 'react'
import { Layout, Nav, Spin, Typography, Select, Card, Button, Toast, Tabs, TabPane } from '@douyinfe/semi-ui'
import {
  IconCustomerSupport,
  IconRefresh,
  IconClear,
  IconSave,
} from '@douyinfe/semi-icons'
import { AuthGuard } from '../lib/auth-guard'
import ProtectedLayout from '../lib/protected-layout'
import { proxy } from '../lib/api-streamer'

const MAX_LOG_LINES = 2000

// 日志内容组件
interface LogContentProps {
  logs: string[];
  isLoading: boolean;
}

const LogContent = ({ logs, isLoading }: LogContentProps) => {
  const logContainerRef = useRef<HTMLDivElement>(null)
  const autoScrollRef = useRef(true)

  const handleScroll = () => {
    const container = logContainerRef.current
    if (!container) return
    const distanceFromBottom = container.scrollHeight - container.scrollTop - container.clientHeight
    autoScrollRef.current = distanceFromBottom <= 50
  }

  useEffect(() => {
    if (isLoading) {
      autoScrollRef.current = true
      return
    }
    if (logs.length === 0) {
      autoScrollRef.current = true
      return
    }
    const container = logContainerRef.current
    if (!container) return
    if (autoScrollRef.current) {
      container.scrollTop = container.scrollHeight
    }
  }, [logs, isLoading])

  if (isLoading) {
    return (
      <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '100%' }}>
        <Spin size="large" />
      </div>
    )
  }

  return (
    <div
      className="log-container"
      ref={logContainerRef}
      onScroll={handleScroll}
      style={{
        height: 'calc(100% - 40px)', // 减去 tabs 的高度
        maxHeight: 'calc(100vh - 180px)', // 设置最大高度
        overflow: 'auto',
        padding: 12,
        backgroundColor: 'var(--semi-color-bg-1)',
        borderRadius: 4,
        whiteSpace: 'pre-wrap',
        wordBreak: 'break-all'
      }}
    >
      {logs.length > 0 ? (
        logs.map((log, index) => (
          <div key={index} style={{ marginBottom: 2 }}>{log}</div>
        ))
      ) : (
        <div style={{ color: 'var(--semi-color-text-2)', textAlign: 'center', marginTop: 20 }}>
          暂无日志内容
        </div>
      )}
    </div>
  )
}

export default function LogViewer() {
  const { Header, Content } = Layout
  const [logs, setLogs] = useState<string[]>([])
  const [isConnected, setIsConnected] = useState(false)
  const [isLoading, setIsLoading] = useState(true)
  const [activeTab, setActiveTab] = useState('ds_update')
  const wsRef = useRef<WebSocket | null>(null);

  return (
    <AuthGuard>
      <ProtectedLayout>
        <LogViewerContent 
          logs={logs}
          setLogs={setLogs}
          isConnected={isConnected}
          setIsConnected={setIsConnected}
          isLoading={isLoading}
          setIsLoading={setIsLoading}
          activeTab={activeTab}
          setActiveTab={setActiveTab}
          wsRef={wsRef}
        />
      </ProtectedLayout>
    </AuthGuard>
  )
}

function LogViewerContent({ logs, setLogs, isConnected, setIsConnected, isLoading, setIsLoading, activeTab, setActiveTab, wsRef }: any) {
  const { Header, Content } = Layout

  const connectWebSocket = () => {
    setIsLoading(true)
    setLogs([])

    // 关闭现有连接
    if (wsRef.current) {
      const prevWs = wsRef.current
      wsRef.current = null
      prevWs.close()
    }

    // 创建新的WebSocket连接
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const configuredApi = process.env.NEXT_PUBLIC_API_SERVER?.trim();
    const server = configuredApi
      ? configuredApi.replace(/^http/i, 'ws').replace(/\/+$/, '')
      : `${protocol}//${window.location.host}`;
    
    // 获取认证信息
    const auth = typeof window !== 'undefined' ? localStorage.getItem('auth') : null;
    // 由于WebSocket API不支持自定义头部，我们将认证信息作为URL参数传递
    // 注意：这不是最佳安全实践，但在当前架构下是可行的解决方案（默认 access log 可能记录查询参数）
    const wsUrl = auth 
      ? `${server}/ws/logs?file=${activeTab}.log&authorization=Basic%20${encodeURIComponent(auth)}`
      : `${server}/ws/logs?file=${activeTab}.log`;

    const ws = new WebSocket(wsUrl)
    wsRef.current = ws

    ws.onopen = () => {
      if (wsRef.current !== ws) return
      setIsConnected(true)
      setIsLoading(false)
      Toast.success('日志连接已建立')
    }

    ws.onmessage = (event) => {
      if (wsRef.current !== ws) return
      setLogs((prev: string[]) => {
        const next = prev.length >= MAX_LOG_LINES ? prev.slice(prev.length - MAX_LOG_LINES + 1) : prev
        return [...next, event.data]
      })
    }

    ws.onerror = (error) => {
      if (wsRef.current !== ws) return
      console.error('WebSocket错误:', error)
      Toast.error('连接错误，请重试')
      setIsLoading(false)
    }

    ws.onclose = () => {
      if (wsRef.current !== ws) return
      setIsConnected(false)
      console.log('WebSocket连接已关闭')
    }
  }

  useEffect(() => {
    connectWebSocket()

    return () => {
      // 组件卸载时关闭WebSocket连接
      if (wsRef.current) {
        console.log('主动关闭WebSocket连接')
        const prevWs = wsRef.current
        wsRef.current = null
        prevWs.close()
      }
    }
  }, [activeTab])

  const handleFileChange = (value: string) => {
    setActiveTab(value)
  }

  const handleRefresh = () => {
    connectWebSocket()
  }

  const handleClear = () => {
    setLogs([])
  }

  const handleDownloadLog = async () => {
    try {
      const res = await proxy(`/static/${activeTab}.log`)
      const blob = await res.blob()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `${activeTab}.log`
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (e: any) {
      Toast.error(`下载日志失败: ${e?.message || '未知错误'}`)
    }
  }

  return (
    <>
      <Header style={{ backgroundColor: 'var(--semi-color-bg-1)' }}>
        <Nav
          style={{ border: 'none' }}
          header={
            <>
              <div
                style={{
                  backgroundColor: 'rgba(var(--semi-blue-4), 1)',
                  borderRadius: 'var(--semi-border-radius-large)',
                  color: 'var(--semi-color-bg-0)',
                  display: 'flex',
                  padding: '6px',
                }}
              >
                <IconCustomerSupport size="large" />
              </div>
              <h4 style={{ marginLeft: '12px' }}>实时日志</h4>
            </>
          }
          mode="horizontal"
        ></Nav>
      </Header>
      <Content
        style={{
          padding: 12,
          backgroundColor: 'var(--semi-color-bg-0)',
          height: 'calc(100vh - 60px)',
          display: 'flex',
          flexDirection: 'column',
        }}
      >
        <Card
          style={{ flex: 1, overflow: 'hidden' }}
          bodyStyle={{ height: '100%', overflow: 'hidden', boxSizing: 'border-box' }}
        >
          <Tabs
            type="line"
            keepDOM={false}
            style={{
              marginTop: -20,
              marginBottom: -20
            }}
            activeKey={activeTab}
            onChange={handleFileChange}
            tabBarExtraContent={
              <div style={{ display: 'flex', gap: 8, alignItems: 'center'}}>
                <Button
                  icon={<IconSave />}
                  onClick={handleDownloadLog}
                  type="primary"
                  theme="solid"
                  size="small"
                >
                  下载
                </Button>
                <Button
                  icon={<IconRefresh />}
                  onClick={handleRefresh}
                  theme="light"
                  size="small"
                >
                  刷新
                </Button>
                <Button
                  icon={<IconClear />}
                  onClick={handleClear}
                  theme="light"
                  size="small"
                >
                  清空
                </Button>
                <Typography.Text
                  type={isConnected ? 'success' : 'danger'}
                  style={{ marginLeft: 8, display: 'flex', alignItems: 'center' }}
                >
                  {isConnected ? '已连接' : '未连接'}
                </Typography.Text>
              </div>
            }
          >
            <TabPane tab="主程序运行日志" itemKey="ds_update">
              <LogContent logs={logs} isLoading={isLoading} />
            </TabPane>
            <TabPane tab="stream-gears下载日志" itemKey="download">
              <LogContent logs={logs} isLoading={isLoading} />
            </TabPane>
            <TabPane tab="mesio下载日志" itemKey="mesio">
              <LogContent logs={logs} isLoading={isLoading} />
            </TabPane>
            <TabPane tab="biliup-rs上传日志" itemKey="upload">
              <LogContent logs={logs} isLoading={isLoading} />
            </TabPane>
          </Tabs>
        </Card>
      </Content>
    </>
  )
}
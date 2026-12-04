import React, { useEffect, useRef, useState } from 'react'
import { fetcher, proxy } from '@/app/lib/api-streamer'
import { QRCodeSVG } from 'qrcode.react'
import { Button, Notification, Spin, Typography } from '@douyinfe/semi-ui'

type QrcodeProps = {
  onSuccess: (e: string) => void | Promise<unknown>
}

const Qrcode: React.FC<QrcodeProps> = ({ onSuccess }) => {
  const [url, setUrl] = useState('')
  const [retrySeq, setRetrySeq] = useState(0)
  const [canRetry, setCanRetry] = useState(false)
  const onSuccessRef = useRef(onSuccess)

  useEffect(() => {
    onSuccessRef.current = onSuccess
  }, [onSuccess])

  useEffect(() => {
    // Create an instance.
    const controller = new AbortController()
    const signal = controller.signal
    setUrl('')
    setCanRetry(false)
    // Register a listenr.
    signal.addEventListener('abort', () => {
      console.log('aborted!')
    })
      ; (async () => {
        let qrData = await fetcher('/v1/get_qrcode', { signal })
        if (signal.aborted) return
        setUrl(qrData['data']['url'])
        let res = await proxy('/v1/login_by_qrcode', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
          },
          body: JSON.stringify(qrData),
          signal: signal,
        })
        if (signal.aborted) return
        if (!(res.status >= 200 && res.status < 300)) {
          throw new Error(await res.text())
        }
        const data = await res.json()
        if (signal.aborted) return
        if (!res.ok) {
          throw new Error(data.message)
        }
        await onSuccessRef.current(data['filename'])
        if (!signal.aborted) {
          setCanRetry(true)
        }
      })().catch(e => {
        if (signal.aborted || e?.name === 'AbortError' || e === 'qrcode exit') {
          return
        }
        console.log(e)
        setCanRetry(true)
        Notification.error({
          title: 'QRcode',
          content: (
            <Typography.Paragraph style={{ maxWidth: 450 }}>
              {e?.message || String(e || '扫码登录失败')}
            </Typography.Paragraph>
          ),
          style: { width: 'min-content' },
        })
      })

    return () => {
      controller.abort('qrcode exit')
    }
  }, [retrySeq])
  if (url === '' && !canRetry) {
    return <Spin />
  }
  return (
    <div
      style={{
        marginTop: 30,
        marginLeft: 'auto',
        marginRight: 'auto',
        width: 'max-content',
        textAlign: 'center',
      }}
    >
      {url !== '' && <QRCodeSVG value={url} />}
      {canRetry && (
        <div style={{ marginTop: 12 }}>
          <Button onClick={() => setRetrySeq(seq => seq + 1)}>刷新二维码</Button>
        </div>
      )}
    </div>
  )
}

export default Qrcode

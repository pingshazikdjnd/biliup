import React, { useEffect, useRef, useState } from 'react'
import { fetcher, sendRequest, proxy } from '@/app/lib/api-streamer'
import { QRCodeSVG } from 'qrcode.react'
import { Notification, Spin, Typography } from '@douyinfe/semi-ui'

type QrcodeProps = {
  onSuccess: (e: string) => void
}

const Qrcode: React.FC<QrcodeProps> = ({ onSuccess }) => {
  const [url, setUrl] = useState('')
  const onSuccessRef = useRef(onSuccess)
  onSuccessRef.current = onSuccess

  useEffect(() => {
    // Create an instance.
    const controller = new AbortController()
    const signal = controller.signal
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
        onSuccessRef.current(data['filename'])
      })().catch(e => {
        if (signal.aborted || e?.name === 'AbortError' || e === 'qrcode exit') {
          return
        }
        console.log(e)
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
  }, [])
  if (url === '') {
    return <Spin />
  }
  return (
    <div
      style={{
        marginTop: 30,
        marginLeft: 'auto',
        marginRight: 'auto',
        width: 'max-content',
      }}
    >
      <QRCodeSVG value={url} />
    </div>
  )
}

export default Qrcode

import { defineConfig } from 'vite'
import uni from '@dcloudio/vite-plugin-uni'

export default defineConfig({
  plugins: [uni()],
  server: {
    // 默认只监听本机。用真手机试拍照时（第 37 节）才临时放到局域网：
    //   PowerShell: $env:DEV_HOST='0.0.0.0'; npm run dev:h5
    // 默认代理到 127.0.0.1:5000；隔离验证可用 DEV_API_TARGET 指向另一个本地后端。
    // ⚠️ 这个开发服务器没有身份认证：只在自己信得过的 Wi-Fi 上开，用完关掉。
    host: process.env.DEV_HOST ?? '127.0.0.1',
    allowedHosts: process.env.DEV_ALLOWED_HOSTS ? process.env.DEV_ALLOWED_HOSTS.split(',') : undefined,
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': { target: process.env.DEV_API_TARGET ?? 'http://127.0.0.1:5000', changeOrigin: true },
      '/health': { target: process.env.DEV_API_TARGET ?? 'http://127.0.0.1:5000', changeOrigin: true }
    }
  }
})

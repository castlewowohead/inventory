import { defineConfig } from 'vite'
import uni from '@dcloudio/vite-plugin-uni'

export default defineConfig({
  plugins: [uni()],
  server: {
    // 默认只监听本机。用真手机试拍照时（第 37 节）才临时放到局域网：
    //   PowerShell: $env:DEV_HOST='0.0.0.0'; npm run dev:h5
    // 代理目标仍是 127.0.0.1:5000，所以 Flask 不必跟着对外监听。
    // ⚠️ 这个开发服务器没有身份认证：只在自己信得过的 Wi-Fi 上开，用完关掉。
    host: process.env.DEV_HOST ?? '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': { target: 'http://127.0.0.1:5000', changeOrigin: true },
      '/health': { target: 'http://127.0.0.1:5000', changeOrigin: true }
    }
  }
})

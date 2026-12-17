// Service Worker：离线缓存看板静态资源 + 数据
const CACHE_NAME = 'astock-dashboard-v1';
const CORE_ASSETS = [
  '/dashboard.html',
  '/manifest.webmanifest',
  '/icon-192.png',
  '/icon-512.png',
  '/data/analysis.json',
  'https://cdn.jsdelivr.net/npm/echarts@5.5.0/dist/echarts.min.js'
];

// 安装：预缓存核心资源
self.addEventListener('install', (e) => {
  e.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(CORE_ASSETS))
  );
  self.skipWaiting();
});

// 激活：清理旧缓存
self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

// 请求：数据走网络优先（拿到最新数据），静态资源缓存优先
self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);

  // 数据 JSON：网络优先，失败回退缓存（保证每日最新数据）
  if (url.pathname.endsWith('analysis.json')) {
    e.respondWith(
      fetch(e.request)
        .then((res) => {
          const clone = res.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(e.request, clone));
          return res;
        })
        .catch(() => caches.match(e.request))
    );
    return;
  }

  // 其它：缓存优先
  e.respondWith(
    caches.match(e.request).then((cached) => cached || fetch(e.request))
  );
});

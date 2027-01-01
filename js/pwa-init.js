// Early PWA install prompt listener & Service Worker registration
// Externalized from index.html to enable strict script-src 'self' CSP (F-04).
window.deferredPrompt = null;

window.addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault();
    window.deferredPrompt = e;

    const btn = document.getElementById('static-install-btn') || document.getElementById('pwa-install-btn');
    if (btn) btn.style.display = 'inline-flex';

    // Auto-show popup on big screens if not dismissed before
    if (window.innerWidth >= 768 && !localStorage.getItem('pwa-popup-dismissed')) {
        setTimeout(() => {
            const modal = document.getElementById('install-modal');
            if (modal && window.deferredPrompt && !localStorage.getItem('pwa-popup-dismissed')) {
                modal.classList.add('active');
            }
        }, 30000);
    }
});

if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
        navigator.serviceWorker.register('sw.js').catch((err) => {
            console.error('ServiceWorker registration failed:', err);
        });
    });
}

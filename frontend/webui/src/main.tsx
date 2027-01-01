import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { appUrl, EMBEDDED } from './lib/base'
import { applyTheme } from './lib/theme'
import { forgetOtherPeople } from './stores/forgetPerson'

// index.html's head script already set data-theme; this also matches theme-color.
applyTheme()
forgetOtherPeople()

// In a host application Munin is not an app of its own. Browsers ask for the
// manifest once the page has loaded, which is after this.
if (EMBEDDED) document.querySelector('link[rel="manifest"]')?.remove()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)

// Nor has it a service worker there: that would answer for the host's whole site.
if (!EMBEDDED && 'serviceWorker' in navigator) {
  navigator.serviceWorker.register(appUrl('/sw.js')).catch(() => {})
}

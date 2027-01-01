import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { appUrl } from './lib/base'
import { HAS } from './lib/installation'
import { watchPerson } from './lib/session'
import { applyTheme } from './lib/theme'
import { forgetOtherPeople } from './stores/forgetPerson'

// index.html's head script already set data-theme; this also matches theme-color.
applyTheme()
forgetOtherPeople()
watchPerson()

// In a host application Munin is not an app of its own. Browsers ask for the
// manifest once the page has loaded, which is after this.
if (!HAS.installable) document.querySelector('link[rel="manifest"]')?.remove()

// Here and not in index.html, which is the same for every installation. The version
// is raised as described there.
if (HAS.support) {
  const script = document.createElement('script')
  script.src = appUrl('/shared/support-widget.js?v=4')
  document.body.append(script)
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)

// Nor has it a service worker there: that would answer for the host's whole site.
if (HAS.installable && 'serviceWorker' in navigator) {
  navigator.serviceWorker.register(appUrl('/sw.js')).catch(() => {})
}

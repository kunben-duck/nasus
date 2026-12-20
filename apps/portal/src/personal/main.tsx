import { createRoot } from 'react-dom/client'
import { I18nProvider } from '../shared/i18n/I18nProvider'
import { App } from './App'
import './personal.css'

createRoot(document.getElementById('root')!).render(<I18nProvider><App /></I18nProvider>)

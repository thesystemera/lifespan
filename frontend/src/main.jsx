import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import App from './App'
import { AuthProvider } from './context/AuthContext'
import { ProcessingProvider } from './context/ProcessingContext'
import { ConfirmProvider } from './context/ConfirmContext'
import ErrorBoundary from './components/ErrorBoundary'

ReactDOM.createRoot(document.getElementById('root')).render(
  <ErrorBoundary>
    <BrowserRouter>
      <AuthProvider>
        <ProcessingProvider>
          <ConfirmProvider>
            <App />
          </ConfirmProvider>
        </ProcessingProvider>
      </AuthProvider>
    </BrowserRouter>
  </ErrorBoundary>,
)

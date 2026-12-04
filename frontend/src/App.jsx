import { lazy, Suspense } from 'react'
import { Routes, Route, Navigate } from 'react-router-dom'
import { useAuth } from './context/AuthContext'
import { DocumentTypesProvider } from './context/DocumentTypesContext'
import ErrorBoundary from './components/ErrorBoundary'
import LoadingState from './design-language/LoadingState'
import Login from './pages/Login'
import './index.css'

const Layout = lazy(() => import('./components/Layout'))
const Dashboard = lazy(() => import('./pages/Dashboard'))
const About = lazy(() => import('./pages/About'))

function PrivateRoute({ children }) {
  const { token } = useAuth()
  if (!token) return <Navigate to="/login" />
  return (
    <DocumentTypesProvider>
      <Suspense fallback={<LoadingState />}>
        <Layout>
          <Suspense fallback={<LoadingState />}>{children}</Suspense>
        </Layout>
      </Suspense>
    </DocumentTypesProvider>
  )
}

function App() {
  return (
    <ErrorBoundary>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route
          path="/"
          element={
            <PrivateRoute>
              <Dashboard />
            </PrivateRoute>
          }
        />
        <Route
          path="/about"
          element={
            <PrivateRoute>
              <About />
            </PrivateRoute>
          }
        />
        <Route path="*" element={<Navigate to="/" />} />
      </Routes>
    </ErrorBoundary>
  )
}

export default App

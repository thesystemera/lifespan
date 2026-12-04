import { Component } from 'react'
import EmptyState from '../design-language/EmptyState'
import { logger } from '../services/logger'

export default class ErrorBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { error: null }
  }

  static getDerivedStateFromError(error) {
    return { error }
  }

  componentDidCatch(error, info) {
    logger.error('ErrorBoundary caught:', error, info.componentStack)
  }

  render() {
    if (this.state.error) {
      return (
        <div className="page" role="alert" style={{ maxWidth: 500, margin: '4rem auto', textAlign: 'center' }}>
          <EmptyState>
            <p><strong>Something went wrong</strong></p>
            <p style={{ color: 'var(--text-secondary)', fontSize: '0.85rem', marginBottom: '1rem' }}>
              {this.state.error.message || 'An unexpected error occurred'}
            </p>
            <button
              type="button"
              className="btn-primary"
              onClick={() => {
                this.setState({ error: null })
                window.location.href = '/'
              }}
            >
              Reload
            </button>
          </EmptyState>
        </div>
      )
    }
    return this.props.children
  }
}

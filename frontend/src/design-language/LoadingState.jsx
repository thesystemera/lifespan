export default function LoadingState({ children }) {
  return <div className="loading">{children || 'Loading...'}</div>
}

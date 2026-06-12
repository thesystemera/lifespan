export default function ErrorState({ children, style }) {
  return <div className="alert alert-error" style={style}>{children}</div>
}

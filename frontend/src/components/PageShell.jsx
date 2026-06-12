export default function PageShell({ embedded, pageClass, children }) {
  if (embedded) {
    return <div className={`${pageClass}-embedded`}>{children}</div>
  }
  return (
    <div className={`page ${pageClass}`}>
      {children}
    </div>
  )
}

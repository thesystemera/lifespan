export function CategoryBadge({ category, subcategory, confidence }) {
  return (
    <div className="category-badge">
      <span className="badge cat">{category || 'other'}</span>
      {subcategory && <span className="sub">{subcategory}</span>}
      {confidence != null && (
        <span className={`conf ${confidence < 0.4 ? 'low' : confidence > 0.8 ? 'high' : ''}`}>
          {Math.round(confidence * 100)}%
        </span>
      )}
    </div>
  )
}

export function ExtractedTable({ title, icon, items, columns }) {
  if (!items || items.length === 0) return null
  return (
    <div className="extracted-section">
      {(() => { const I = icon; return <h4><I size={16} /> {title}</h4> })()}
      <table className="data-table">
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c.key}>{c.label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {items.map((item, i) => (
            <tr key={i}>
              {columns.map((c) => (
                <td key={c.key}>
                  {c.render ? c.render(item[c.key], item) : (item[c.key] || '—')}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function ExtractedPills({ title, icon, items }) {
  if (!items || items.length === 0) return null
  return (
    <div className="extracted-section">
      {(() => { const I = icon; return <h4><I size={16} /> {title}</h4> })()}
      <div className="pill-list">
        {items.map((item, i) => (
          <div className="pill" key={i}>
            <strong>{item.name}</strong>
            {item.dosage && <span>{item.dosage}</span>}
            {item.frequency && <span>{item.frequency}</span>}
            {item.dose_mg && <span>{item.dose_mg}mg</span>}
            {item.quantity && <span>{'×'}{item.quantity}</span>}
          </div>
        ))}
      </div>
    </div>
  )
}

export function ExtractedList({ title, icon, items, render }) {
  if (!items || items.length === 0) return null
  return (
    <div className="extracted-section">
      {(() => { const I = icon; return <h4><I size={16} /> {title}</h4> })()}
      <ul className="diagnosis-list">
        {items.map((item, i) => (
          <li key={i}>{render ? render(item) : JSON.stringify(item)}</li>
        ))}
      </ul>
    </div>
  )
}

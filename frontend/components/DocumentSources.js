export default function DocumentSources({ sources }) {
  return sources.map((source, index) => (
    <details key={source.id ?? index} style={{ margin: "8px 0", overflowWrap: "anywhere" }}>
      <summary style={{ cursor: "pointer", fontWeight: 600 }}>
        {source.name}{source.page ? ` · page ${source.page}` : ""}
      </summary>
      <p style={{ marginTop: 6, lineHeight: 1.6 }}>{source.text}</p>
    </details>
  ));
}

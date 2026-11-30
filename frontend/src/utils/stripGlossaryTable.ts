/** Lines after a '---': a table starts within a heading's reach and little text follows it. */
function opensTrailingTable(after: string[]): boolean {
  const rest = after.map(l => l.trim()).filter(Boolean)
  let k = 0
  while (k < rest.length && k < 2 && !rest[k].startsWith('|')) k++ // "**Glossary Update**"
  if (k >= rest.length || !rest[k].startsWith('|')) return false
  while (k < rest.length && rest[k].startsWith('|')) k++
  return rest.length - k <= 3 // a short note after the table is fine
}

/** Remove the trailing glossary table from translated content. */
export function stripGlossaryTable(content: string): string {
  if (!content) return content
  const lines = content.split('\n')

  // Strategy 1: a '---' that opens the trailing table. A scene break further up
  // does not count just because a table appears somewhere below it.
  for (let i = lines.length - 1; i >= 0; i--) {
    if (/^-{3,}\s*$/.test(lines[i].trim()) && opensTrailingTable(lines.slice(i + 1))) {
      return lines.slice(0, i).join('\n').trimEnd()
    }
  }

  // Strategy 2: last pipe table block + optional blank lines / bold heading above
  let end = lines.length - 1
  while (end >= 0 && !lines[end].trim()) end--

  // The last row may be cut off mid-way ("| " when the output stopped inside the
  // table), so the final line only has to open like a row.
  if (end >= 0 && lines[end].trim().startsWith('|')) {
    let start = end
    while (start > 0 && /^\|.+\|$/.test(lines[start - 1].trim())) start--

    let stripFrom = start
    for (let i = start - 1; i >= Math.max(-1, start - 5); i--) {
      const s = lines[i].trim()
      if (!s || /^\*\*[^*]+\*\*[:\s]*$/.test(s)) { stripFrom = i } else break
    }
    return lines.slice(0, stripFrom).join('\n').trimEnd()
  }

  return content
}

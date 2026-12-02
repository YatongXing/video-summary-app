import type { ReactNode } from 'react'

type InlineNode = string | ReactNode

const SAFE_URL = /^https?:\/\//i

function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = []
  const pattern = /(`+[^`]+`+)|(\[([^\]\n]+)\]\(([^)\n]+)\))|(\*\*([^*\n]+)\*\*|__([^_\n]+)__)|(\*([^*\n]+)\*)/g
  let lastIndex = 0
  let match: RegExpExecArray | null
  let tokenIndex = 0

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(text.slice(lastIndex, match.index))
    }
    const key = `${keyPrefix}-${tokenIndex++}`
    if (match[1]) {
      const raw = match[1]
      const ticks = raw.match(/^`+/)?.[0].length ?? 1
      const inner = raw.slice(ticks, raw.length - ticks)
      nodes.push(
        <code key={key} className="md-inline-code">
          {inner}
        </code>,
      )
    } else if (match[2]) {
      const label = match[3]
      const target = match[4].trim().split(/\s+/)[0].replace(/^<|>$/g, '')
      if (SAFE_URL.test(target)) {
        nodes.push(
          <a key={key} href={target} target="_blank" rel="noopener noreferrer">
            {renderInline(label, `${key}-a`)}
          </a>,
        )
      } else {
        nodes.push(label)
      }
    } else if (match[5]) {
      const boldText = match[6] ?? match[7] ?? ''
      nodes.push(<strong key={key}>{renderInline(boldText, `${key}-b`)}</strong>)
    } else if (match[8]) {
      const italicText = match[9] ?? ''
      nodes.push(<em key={key}>{renderInline(italicText, `${key}-i`)}</em>)
    }
    lastIndex = pattern.lastIndex
  }

  if (lastIndex < text.length) {
    nodes.push(text.slice(lastIndex))
  }
  return nodes
}

type ListItem = {
  ordered: boolean
  indent: number
  text: string
  children: ListNode[]
}

type ListNode = {
  ordered: boolean
  items: ListItem[]
}

const ORDERED_LINE = /^(\s*)(\d+)[.)]\s+(.*)$/
const UNORDERED_LINE = /^(\s*)[-*+]\s+(.*)$/
const FENCE_OPEN = /^\s*(`{3,}|~{3,})(.*)$/
const HEADING_LINE = /^\s*(#{1,4})\s+(.*?)\s*#*$/
const HR_LINE = /^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/
const QUOTE_LINE = /^\s*>\s?(.*)$/
const TABLE_ROW = /^\s*\|.*\|\s*$/
const TABLE_SEPARATOR = /^\s*\|(?:\s*:?-{3,}:?\s*\|)+\s*$/

function parseListLine(line: string): { indent: number; ordered: boolean; text: string } | null {
  const ordered = ORDERED_LINE.exec(line)
  if (ordered) {
    return { indent: ordered[1].replace(/\t/g, '  ').length, ordered: true, text: ordered[3] }
  }
  const unordered = UNORDERED_LINE.exec(line)
  if (unordered) {
    return { indent: unordered[1].replace(/\t/g, '  ').length, ordered: false, text: unordered[2] }
  }
  return null
}

function parseListBlock(lines: string[], startIndex: number): { node: ListNode; nextIndex: number } {
  const flat: { indent: number; ordered: boolean; text: string }[] = []
  let idx = startIndex
  while (idx < lines.length) {
    const line = lines[idx]
    if (!line.trim()) {
      const lookahead = lines[idx + 1]
      if (lookahead && parseListLine(lookahead)) {
        idx += 1
        continue
      }
      break
    }
    const parsed = parseListLine(line)
    if (parsed) {
      flat.push(parsed)
      idx += 1
      continue
    }
    if (/^\s{2,}\S/.test(line) && flat.length > 0) {
      flat[flat.length - 1].text += ' ' + line.trim()
      idx += 1
      continue
    }
    break
  }

  function buildTree(pos: number, baseIndent: number, ordered: boolean): { list: ListNode; next: number } {
    const items: ListItem[] = []
    let cursor = pos
    while (cursor < flat.length) {
      const entry = flat[cursor]
      if (entry.indent < baseIndent) break
      if (entry.indent > baseIndent && items.length > 0) {
        const sub = buildTree(cursor, entry.indent, entry.ordered)
        items[items.length - 1].children.push(sub.list)
        cursor = sub.next
        continue
      }
      if (entry.ordered !== ordered && items.length > 0 && entry.indent === baseIndent) {
        break
      }
      items.push({ ordered: entry.ordered, indent: entry.indent, text: entry.text, children: [] })
      cursor += 1
    }
    return { list: { ordered, items }, next: cursor }
  }

  const root = flat[0]
  return { node: buildTree(0, root.indent, root.ordered).list, nextIndex: idx }
}

function renderList(list: ListNode, keyPrefix: string): ReactNode {
  const Tag = list.ordered ? 'ol' : 'ul'
  return (
    <Tag key={keyPrefix}>
      {list.items.map((item, idx) => (
        <li key={`${keyPrefix}-${idx}`}>
          {renderInline(item.text, `${keyPrefix}-${idx}-t`)}
          {item.children.map((child, childIdx) => renderList(child, `${keyPrefix}-${idx}-c-${childIdx}`))}
        </li>
      ))}
    </Tag>
  )
}

function splitTableCells(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map((cell) => cell.trim())
}

export default function MarkdownNote({ content }: { content: string }) {
  const normalized = content.replace(/\r\n?/g, '\n')
  const lines = normalized.split('\n')
  const blocks: InlineNode[] = []
  let idx = 0
  let blockKey = 0

  while (idx < lines.length) {
    const line = lines[idx]
    if (!line.trim()) {
      idx += 1
      continue
    }

    const fenceMatch = FENCE_OPEN.exec(line)
    if (fenceMatch) {
      const markerChar = fenceMatch[1][0]
      const markerLen = fenceMatch[1].length
      const closePattern = new RegExp(`^\\s*${markerChar === '`' ? '`' : '~'}{${markerLen},}\\s*$`)
      const codeLines: string[] = []
      idx += 1
      while (idx < lines.length && !closePattern.test(lines[idx])) {
        codeLines.push(lines[idx])
        idx += 1
      }
      if (idx < lines.length) idx += 1
      blocks.push(
        <pre key={`b-${blockKey++}`} className="md-code-block">
          <code>{codeLines.join('\n')}</code>
        </pre>,
      )
      continue
    }

    if (HR_LINE.test(line)) {
      blocks.push(<hr key={`b-${blockKey++}`} className="md-divider" />)
      idx += 1
      continue
    }

    const headingMatch = HEADING_LINE.exec(line)
    if (headingMatch) {
      const level = headingMatch[1].length
      const key = `b-${blockKey++}`
      const inner = renderInline(headingMatch[2], key)
      if (level === 1) blocks.push(<h2 key={key} className="md-h1">{inner}</h2>)
      else if (level === 2) blocks.push(<h3 key={key} className="md-h2">{inner}</h3>)
      else if (level === 3) blocks.push(<h4 key={key} className="md-h3">{inner}</h4>)
      else blocks.push(<h5 key={key} className="md-h4">{inner}</h5>)
      idx += 1
      continue
    }

    if (TABLE_ROW.test(line) && idx + 1 < lines.length && TABLE_SEPARATOR.test(lines[idx + 1])) {
      const headers = splitTableCells(line)
      idx += 2
      const rows: string[][] = []
      while (idx < lines.length && TABLE_ROW.test(lines[idx])) {
        rows.push(splitTableCells(lines[idx]))
        idx += 1
      }
      const key = `b-${blockKey++}`
      blocks.push(
        <div key={key} className="md-table-wrap">
          <table className="md-table">
            <thead>
              <tr>
                {headers.map((cell, cIdx) => (
                  <th key={`${key}-h-${cIdx}`}>{renderInline(cell, `${key}-h-${cIdx}`)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, rIdx) => (
                <tr key={`${key}-r-${rIdx}`}>
                  {headers.map((_, cIdx) => (
                    <td key={`${key}-r-${rIdx}-c-${cIdx}`}>
                      {renderInline(row[cIdx] ?? '', `${key}-r-${rIdx}-c-${cIdx}`)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      )
      continue
    }

    if (QUOTE_LINE.test(line)) {
      const quoteLines: string[] = []
      while (idx < lines.length) {
        const q = QUOTE_LINE.exec(lines[idx])
        if (!q) break
        quoteLines.push(q[1])
        idx += 1
      }
      const key = `b-${blockKey++}`
      blocks.push(
        <blockquote key={key} className="md-quote">
          {quoteLines.map((qLine, qIdx) => (
            <p key={`${key}-q-${qIdx}`}>{renderInline(qLine, `${key}-q-${qIdx}`)}</p>
          ))}
        </blockquote>,
      )
      continue
    }

    if (parseListLine(line)) {
      const { node, nextIndex } = parseListBlock(lines, idx)
      blocks.push(renderList(node, `b-${blockKey++}`))
      idx = nextIndex
      continue
    }

    const paragraphLines: string[] = []
    while (idx < lines.length) {
      const current = lines[idx]
      if (
        !current.trim() ||
        FENCE_OPEN.test(current) ||
        HR_LINE.test(current) ||
        HEADING_LINE.test(current) ||
        QUOTE_LINE.test(current) ||
        parseListLine(current) ||
        (TABLE_ROW.test(current) && idx + 1 < lines.length && TABLE_SEPARATOR.test(lines[idx + 1]))
      ) {
        break
      }
      paragraphLines.push(current.trim())
      idx += 1
    }
    const key = `b-${blockKey++}`
    blocks.push(
      <p key={key}>{renderInline(paragraphLines.join(' '), key)}</p>,
    )
  }

  return <div className="markdown-note">{blocks}</div>
}

import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

function isSafeHref(href?: string): boolean {
  if (!href) return false
  return /^https?:\/\//i.test(href)
}

export default function MarkdownNote({ content }: { content: string }) {
  return (
    <div className="markdown-note">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a({ href, children }) {
            if (!isSafeHref(href)) return <span>{children}</span>
            return (
              <a href={href} target="_blank" rel="noopener noreferrer">
                {children}
              </a>
            )
          },
          img({ alt }) {
            return <span>{alt ? `[${alt}]` : ''}</span>
          },
          table({ children }) {
            return (
              <div className="md-table-wrap">
                <table>{children}</table>
              </div>
            )
          },
        }}
      >
        {content}
      </ReactMarkdown>
    </div>
  )
}

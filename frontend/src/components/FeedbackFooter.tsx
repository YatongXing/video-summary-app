import { useI18n } from '../i18n'

export default function FeedbackFooter({ configured }: { configured: unknown }) {
  const { t } = useI18n()
  if (
    !(
      typeof configured === 'string'
      && configured.length <= 254
      && /^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?\.[a-zA-Z]{2,}$/.test(configured)
    )
  ) {
    return null
  }
  return (
    <footer className="feedback-footer" aria-label={t.feedback.ariaLabel}>
      {t.feedback.prompt}<a href={`mailto:${configured}`}>{configured}</a>
    </footer>
  )
}

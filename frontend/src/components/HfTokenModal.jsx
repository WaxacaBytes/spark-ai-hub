import { useEffect, useState } from 'react'
import { useStore } from '../store'
import { Modal } from './Page'

export default function HfTokenModal() {
  const request = useStore((s) => s.hfTokenRequest)
  const resolveHfToken = useStore((s) => s.resolveHfToken)
  const cancelHfToken = useStore((s) => s.cancelHfToken)
  const recipes = useStore((s) => s.recipes)
  const [token, setToken] = useState('')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!request) {
      setToken('')
      setError('')
      setSaving(false)
    }
  }, [request])

  if (!request) return null

  const recipe = recipes.find((r) => r.slug === request.slug)
  const verb = request.action === 'install' ? 'install' : 'launch'

  const submit = async () => {
    if (!token.trim()) return
    setSaving(true)
    setError('')
    const result = await resolveHfToken(token)
    if (!result.ok) {
      setError(result.error || 'Failed to save token')
      setSaving(false)
    }
  }

  return (
    <Modal
      title="Hugging Face token needed"
      about={<>The files of {recipe?.name || request.slug} need a Hugging Face account. Paste an access token to {verb} it.</>}
      onClose={cancelHfToken}
      actions={<>
        <button type="button" onClick={cancelHfToken} className="btn btn-quiet">Cancel</button>
        <button type="button" onClick={submit} disabled={!token.trim() || saving} className="btn btn-primary">
          {saving ? 'Saving…' : `Save and ${verb}`}
        </button>
      </>}
    >
      <input
        type="password"
        placeholder="hf_…"
        aria-label="Hugging Face token"
        value={token}
        onChange={(e) => setToken(e.target.value)}
        onKeyDown={(e) => e.key === 'Enter' && submit()}
        className="w-full rounded-xl border border-outline-dim bg-surface-high px-4 py-2.5 font-mono text-sm text-text focus:border-primary focus:outline-none"
        autoFocus
      />
      <a href="https://huggingface.co/settings/tokens" target="_blank" rel="noreferrer"
        className="mt-2 inline-block text-sm text-primary no-underline hover:underline">Get a token ↗</a>
      {error && <p className="m-0 mt-2 text-sm text-error">{error}</p>}
    </Modal>
  )
}

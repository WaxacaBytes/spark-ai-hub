import { useEffect, useState } from 'react'
import { Page, PageHead, SectionHead } from '../components/Page'
import RepoSources from '../components/RepoSources'

export default function Settings() {
  const [hasKey, setHasKey] = useState(null)
  const [key, setKey] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    fetch('/api/system/civitai-key')
      .then((res) => {
        if (!res.ok) throw new Error('Could not check the Civitai key.')
        return res.json()
      })
      .then((data) => setHasKey(data.has_key))
      .catch(() => setError('Could not check the Civitai key.'))
  }, [])

  const save = async (event) => {
    event.preventDefault()
    const token = key.trim()
    if (!token || saving) return
    setSaving(true)
    setError('')
    try {
      const res = await fetch('/api/system/civitai-key', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token }),
      })
      if (!res.ok) throw new Error('Could not save the Civitai key.')
      setHasKey(true)
      setKey('')
    } catch {
      setError('Could not save the Civitai key.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Page narrow>
      <PageHead title="Settings" about="For everyone on this Hub. Only admins see this page." />

      <RepoSources />

      <section className="flex flex-col gap-3">
        <SectionHead title="Civitai key" note={hasKey === null ? null : hasKey ? 'Saved' : 'Not set'} />
        <p className="m-0 text-sm text-text-muted">
          Lets the Hub download LoRAs that Civitai only gives to signed-in people.{' '}
          <a href="https://civitai.com/user/account" target="_blank" rel="noopener noreferrer" className="text-primary no-underline hover:underline">Get a key ↗</a>
        </p>
        <form onSubmit={save} className="flex gap-2">
          <input
            type="password"
            autoComplete="off"
            aria-label="Civitai key"
            value={key}
            onChange={(event) => setKey(event.target.value)}
            placeholder={hasKey ? 'Paste a new key to replace it' : 'Paste the key'}
            className="min-w-0 flex-1 rounded-xl border border-outline-dim bg-surface-high px-4 py-2 text-sm text-text outline-none placeholder:text-text-dim focus:border-primary/40"
          />
          <button type="submit" disabled={!key.trim() || saving} className="btn btn-primary">{saving ? 'Saving…' : 'Save'}</button>
        </form>
        {error && <p role="alert" className="m-0 text-sm text-error">{error}</p>}
      </section>
    </Page>
  )
}

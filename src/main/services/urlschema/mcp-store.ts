// Only an opaque RavenAIService ticket can cross the external protocol boundary.
const pending = new Set<string>()

export function queueStoreInstall(url: string): boolean {
  const match = /^raven:\/\/mcp-store\/install\?ticket=([a-f0-9]{64})$/.exec(url)
  if (!match || pending.size >= 16 || pending.has(match[1])) return false
  pending.add(match[1])
  return true
}

export function takeStoreInstalls(): string[] {
  const tickets = [...pending]
  pending.clear()
  return tickets
}

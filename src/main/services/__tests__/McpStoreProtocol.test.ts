import { describe, expect, it } from 'vitest'

import { queueStoreInstall, takeStoreInstalls } from '../urlschema/mcp-store'

describe('MCP Store links', () => {
  const ticket = 'a'.repeat(64)
  const url = `raven://mcp-store/install?ticket=${ticket}`

  it('holds a link received before login and delivers it once', () => {
    expect(queueStoreInstall(url)).toBe(true)
    expect(queueStoreInstall(url)).toBe(false)
    expect(takeStoreInstalls()).toEqual([ticket])
    expect(takeStoreInstalls()).toEqual([])
  })

  it('accepts only a ticket, never a command, provider configuration or server URL', () => {
    for (const invalid of [
      'raven://mcp/install?servers=example',
      'raven://mcp-store/install?ticket=short',
      `${url}&command=example`,
      `${url}#other`,
      `${url}&baseUrl=http://localhost`
    ]) {
      expect(queueStoreInstall(invalid)).toBe(false)
    }
    expect(takeStoreInstalls()).toEqual([])
  })
})

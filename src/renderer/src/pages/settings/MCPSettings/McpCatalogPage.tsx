import { useMcpCatalog } from '@renderer/context/McpCatalogContext'
import { useRavenAccount } from '@renderer/context/RavenAccountContext'
import { LX10_PACKAGE_ID, managedMcpServerId, type McpCatalogError } from '@shared/mcpCatalog'
import { Alert, Button, Empty, Spin } from 'antd'
import { Download, RefreshCw, Settings2 } from 'lucide-react'
import type { FC } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router-dom'
import styled from 'styled-components'

const errorLabel: Record<McpCatalogError, string> = {
  archive: 'settings.mcp.catalog.errors.archive',
  service: 'settings.mcp.catalog.errors.service',
  signature: 'settings.mcp.catalog.errors.signature',
  startup: 'settings.mcp.catalog.errors.startup',
  ticket: 'settings.mcp.catalog.errors.ticket',
  unavailable: 'settings.mcp.catalog.errors.unavailable'
}

const McpCatalogPage: FC = () => {
  const { t } = useTranslation()
  const { config } = useRavenAccount()
  const { snapshot, sync, syncing, installing } = useMcpCatalog()
  const navigate = useNavigate()
  const installedById = new Map(snapshot.installed.map((entry) => [entry.id, entry]))
  const requested = snapshot.requestedId && installedById.get(snapshot.requestedId)
  const publishedIds = new Set(snapshot.releases.map((entry) => entry.id))
  const items = new Map(snapshot.installed.map((entry) => [entry.id, entry]))
  snapshot.releases.forEach((entry) => items.set(entry.id, entry))

  return (
    <Page aria-label={t('settings.mcp.catalog.title')}>
      <Content>
        <Heading>
          <div>
            <h1>{t('settings.mcp.catalog.title')}</h1>
            <Endpoint title={config?.baseUrl}>{config?.baseUrl || 'RavenAIService'}</Endpoint>
          </div>
          <Button icon={<RefreshCw size={16} />} loading={syncing} onClick={() => void sync()}>
            {t('settings.mcp.catalog.sync')}
          </Button>
        </Heading>
        {installing && <Alert type="info" showIcon message={t('settings.mcp.catalog.installing')} />}
        {!installing && snapshot.error && <Alert type="warning" showIcon message={t(errorLabel[snapshot.error])} />}
        {!installing && !snapshot.error && requested && !snapshot.errors[requested.id] && (
          <Alert
            type="success"
            showIcon
            message={t('settings.mcp.catalog.installed', { name: requested.name, version: requested.version })}
          />
        )}
        {items.size === 0 &&
          (syncing ? (
            <EmptyState>
              <Spin />
            </EmptyState>
          ) : (
            <EmptyState>
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('settings.mcp.catalog.empty')} />
            </EmptyState>
          ))}
        {items.size > 0 && (
          <ReleaseList aria-label={t('settings.mcp.catalog.title')}>
            {[...items.values()].map((release) => {
              const installed = installedById.get(release.id)
              const failure = snapshot.errors[release.id]
              return (
                <Release key={release.id} data-package-id={release.id}>
                  <ReleaseInfo>
                    <h2>{release.name}</h2>
                    {release.description && <p>{release.description}</p>}
                    <Versions>
                      {publishedIds.has(release.id) && (
                        <span>
                          {t('settings.mcp.catalog.publishedVersion')} <code>{release.version}</code>
                        </span>
                      )}
                      {installed && (
                        <span>
                          {t('settings.mcp.catalog.localVersion')} <code>{installed.version}</code>
                        </span>
                      )}
                    </Versions>
                    {release.release_notes && <Notes>{release.release_notes}</Notes>}
                    {failure && <ErrorText role="alert">{t(errorLabel[failure])}</ErrorText>}
                  </ReleaseInfo>
                  <Button
                    icon={installed ? <Settings2 size={16} /> : <Download size={16} />}
                    disabled={syncing && !installed}
                    type={installed ? 'default' : 'primary'}
                    onClick={() =>
                      installed
                        ? navigate(`/settings/mcp/settings/${managedMcpServerId(release.id)}`)
                        : void sync(release.id)
                    }>
                    {t(installed ? 'settings.mcp.catalog.configure' : 'settings.mcp.catalog.install')}
                  </Button>
                </Release>
              )
            })}
          </ReleaseList>
        )}
        {installedById.has(LX10_PACKAGE_ID) && <Footer>{t('settings.mcp.catalog.activation')}</Footer>}
      </Content>
    </Page>
  )
}

const Page = styled.main`
  flex: 1;
  min-width: 0;
  overflow: auto;
  background: var(--color-background);
`

const Content = styled.div`
  max-width: 920px;
  display: grid;
  gap: 20px;
  margin: 0 auto;
  padding: 32px clamp(16px, 5vw, 48px);
`

const Heading = styled.header`
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 14px;
  min-width: 0;
  > div {
    min-width: 0;
  }
  h1 {
    margin: 0 0 5px;
    font-size: 25px;
    letter-spacing: -0.02em;
  }
`

const Endpoint = styled.div`
  color: var(--color-text-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
`

const ReleaseList = styled.ul`
  list-style: none;
  padding: 0;
  margin: 0;
  border: 1px solid var(--color-border);
  border-radius: 12px;
`

const Release = styled.li`
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 18px;
  padding: 20px;
  & + & {
    border-top: 1px solid var(--color-border);
  }
  @media (max-width: 520px) {
    flex-wrap: wrap;
  }
`

const ReleaseInfo = styled.div`
  min-width: 0;
  overflow-wrap: anywhere;
  h2 {
    margin: 0 0 5px;
    font-size: 16px;
  }
  p {
    margin: 0 0 8px;
  }
`

const Versions = styled.div`
  display: flex;
  flex-wrap: wrap;
  gap: 4px 16px;
  font-size: 13px;
  color: var(--color-text-2);
`

const Notes = styled.div`
  white-space: pre-wrap;
  font-size: 13px;
  margin-top: 9px;
`

const ErrorText = styled.div`
  color: var(--color-error);
  margin-top: 8px;
`

const Footer = styled.p`
  font-size: 13px;
  color: var(--color-text-2);
  margin: 0;
`

const EmptyState = styled.div`
  display: grid;
  place-items: center;
  min-height: 180px;
  border: 1px dashed var(--color-border);
  border-radius: 12px;
`

export default McpCatalogPage

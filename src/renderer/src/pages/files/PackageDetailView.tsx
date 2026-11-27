import {
  CloseOutlined,
  CopyOutlined,
  DeleteOutlined,
  ExclamationCircleOutlined,
  FolderOpenOutlined,
  UploadOutlined
} from '@ant-design/icons'
import { Button, Card, Descriptions, Flex, Form, Input, message, Popconfirm, Select, Switch, Tag, Tooltip } from 'antd'
import dayjs from 'dayjs'
import { Package as PackageIcon } from 'lucide-react'
import { FC, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import styled from 'styled-components'

import { HTTPUploadStatus } from '@shared/PackageUploadEvent'
import { usePackages } from '../../hooks/usePackages'
import { ipAddressService } from '../../services/IPAddressService'
import { loggerService } from '../../services/LoggerService'
import { cancelHttpUpload, startHttpUpload, useHttpUploadTask } from '../../services/PackageUploadStore'
import { HTTPConfig, Package, PackageMetadata, PackageType } from '../../types/package'
import { formatFileSize } from '../../utils'

interface PackageDetailViewProps {
  package: Package
  onClose: () => void
  onPackageUpdated?: (updatedPackage: Package) => void
}

const PackageDetailView: FC<PackageDetailViewProps> = ({ package: pkg, onClose, onPackageUpdated }) => {
  const { t } = useTranslation()
  const { updatePackageMetadata, deletePackage, openPackageLocation, uploadToFTP } = usePackages()
  const [loading, setLoading] = useState(false)
  const [showPrompt, setShowPrompt] = useState(false)
  const [promptText, setPromptText] = useState('')
  const [form] = Form.useForm()
  const uploadTask = useHttpUploadTask(pkg.id)
  const lastUploadStatusRef = useRef<HTTPUploadStatus | null>(null)
  const isHttpUploading = uploadTask ? uploadTask.status === 'started' || uploadTask.status === 'progress' : false
  const uploadStatusText: Record<HTTPUploadStatus, string> = {
    started: t('files.package.uploading') || '准备上传',
    progress: t('files.package.uploading') || '上传中',
    success: t('common.completed') || '已完成',
    failed: t('common.failed') || '失败',
    cancelled: t('common.cancel') || '已取消'
  }
  const uploadStatusColor: Record<HTTPUploadStatus, string> = {
    started: 'blue',
    progress: 'blue',
    success: 'green',
    failed: 'red',
    cancelled: 'orange'
  }

  // Initialize form with current metadata
  const initializeForm = () => {
    const normalizedComponents: string[] = (pkg.metadata.components || [])
      .map((c: any) => (typeof c === 'string' ? c : c?.name ? (c.version ? `${c.name}@${c.version}` : c.name) : ''))
      .filter(Boolean)

    form.setFieldsValue({
      isPatch: pkg.metadata.isPatch,
      components: normalizedComponents,
      description: pkg.metadata.description,
      tags: pkg.metadata.tags,
      customFields: pkg.metadata.customFields
    })
  }

  // Load Release Note content from si.ini file
  const loadReleaseNoteContent = async () => {
    try {
      const releaseNote = await window.api.package.parseReleaseNote(pkg.path)
      if (releaseNote && releaseNote.trim()) {
        // Update the description field with Release Note content if description is empty
        const currentDescription = form.getFieldValue('description')
        if (!currentDescription || currentDescription.trim() === '') {
          form.setFieldValue('description', releaseNote)
          // Auto save the updated description
          handleAutoSave()
        }
      }
    } catch (error) {
      loggerService.error('Error loading release note content:', error as Error)
    }
  }

  useEffect(() => {
    initializeForm()
    loadReleaseNoteContent()
    // Initialize IP address service
    ipAddressService.initialize()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pkg.id])

  useEffect(() => {
    if (!uploadTask) {
      lastUploadStatusRef.current = null
      return
    }
    if (uploadTask.status !== lastUploadStatusRef.current) {
      if (uploadTask.status === 'success') {
        message.success(t('files.package.upload_success'))
      } else if (uploadTask.status === 'failed') {
        message.error(uploadTask.error || t('files.package.upload_failed'))
      } else if (uploadTask.status === 'cancelled') {
        message.info(t('common.cancel') || '上传已取消')
      }
    }
    lastUploadStatusRef.current = uploadTask.status
  }, [uploadTask, t])

  // Auto save metadata
  const handleAutoSave = async () => {
    if (loading) return
    try {
      const values = form.getFieldsValue(true)
      setLoading(true)

      // denormalize components back to union type: string | { name, version? }
      const denormalizedComponents = (values.components || [])
        .map((item: any) => {
          if (typeof item === 'string') {
            // allow syntax "name@version" to capture version
            const [namePart, versionPart] = item.split('@')
            if (versionPart) {
              return { name: namePart, version: versionPart }
            }
            return namePart
          }
          if (item && typeof item === 'object') return item
          return null
        })
        .filter(Boolean)

      const updatedMetadata: PackageMetadata = {
        ...pkg.metadata,
        isPatch: !!values.isPatch,
        components: denormalizedComponents as any,
        description: values.description || '',
        tags: values.tags || []
      }

      const success = await updatePackageMetadata(pkg.id, updatedMetadata)
      if (success) {
        message.success(t('files.package.metadata_updated'))
        const updatedPackage = { ...pkg, metadata: updatedMetadata }
        onPackageUpdated?.(updatedPackage)
      } else {
        message.error(t('files.package.metadata_update_failed'))
      }
    } catch (error) {
      loggerService.error('Error saving metadata:', error as Error)
      message.error(t('files.package.metadata_update_failed'))
    } finally {
      setLoading(false)
    }
  }

  // Handle package deletion
  const handleDelete = async () => {
    setLoading(true)
    try {
      const success = await deletePackage(pkg.id)
      if (success) {
        message.success(t('files.package.deleted'))
        onClose()
      } else {
        message.error(t('files.package.delete_failed'))
      }
    } catch (error) {
      loggerService.error('Error deleting package:', error as Error)
      message.error(t('files.package.delete_failed'))
    } finally {
      setLoading(false)
    }
  }

  // Handle opening package location
  const handleOpenLocation = async () => {
    await openPackageLocation(pkg.path)
  }

  // Handle copying prompt text
  const handleCopyPrompt = async () => {
    try {
      await navigator.clipboard.writeText(promptText)
      message.success(t('common.copied'))
    } catch (error) {
      loggerService.error('Error copying to clipboard:', error as Error)
      message.error(t('common.copy_failed'))
    }
  }

  // Handle upload to device (FTP)
  const handleUploadToDevice = async () => {
    const ftpConfig = { ...ipAddressService.getFTPConfig(), remotePath: '/firmware' }

    loggerService.info('使用动态IP地址进行FTP上传', {
      host: ftpConfig.host,
      packageName: pkg.name
    })

    // 创建提示词并设置状态
    const text = `将${pkg.name}对星载基带载荷进行重构任务`
    setPromptText(text)
    setShowPrompt(true)

    try {
      // 复制到剪贴板
      await navigator.clipboard.writeText(text)

      setLoading(true)
      const success = await uploadToFTP(pkg.id, ftpConfig)
      if (success) {
        message.success(t('files.package.upload_success'))
        loggerService.info(`Package uploaded successfully to FTP: ${pkg.name}`)
      } else {
        message.error(t('files.package.upload_failed'))
        loggerService.error(`Failed to upload package to FTP: ${pkg.name}`)
      }
    } catch (error) {
      message.error(t('files.package.upload_failed'))
      loggerService.error('Error uploading package to FTP:', error as Error)
    } finally {
      setLoading(false)
    }
  }

  // Handle upload to server (HTTP)
  const handleUploadToServer = async () => {
    try {
      // Resolve the package-server endpoint from the configured RavenAIService
      // base URL so it follows the same host switch as the Agent workbench.
      const { baseUrl } = await window.api.ravenAIService.getConfig()
      const defaultHttpConfig: HTTPConfig = {
        url: `${baseUrl.replace(/\/+$/, '')}/api/upload`,
        method: 'POST',
        headers: {
          'Content-Type': 'multipart/form-data'
        }
      }

      const { success, error } = await startHttpUpload(pkg.id, defaultHttpConfig, pkg.name)
      if (!success && error) {
        message.error(`${t('files.package.upload_failed')}: ${error}`)
        loggerService.error(`Failed to start HTTP upload: ${pkg.name}`, error)
      } else {
        message.info(t('files.package.uploading') || '正在上传到服务器...')
        loggerService.info(`Started HTTP upload for package: ${pkg.name}`)
      }
    } catch (error) {
      message.error(t('files.package.upload_failed'))
      loggerService.error('Error uploading package to HTTP server:', error as Error)
    }
  }

  // Get package type color for tags
  const getPackageTypeColor = (packageType: PackageType): string => {
    switch (packageType) {
      case PackageType.LINGXI_10:
        return 'blue'
      case PackageType.LINGXI_07A:
        return 'green'
      case PackageType.KA_TX:
        return 'red'
      case PackageType.KA_RX:
        return 'magenta'
      case PackageType.CONFIG:
        return 'orange'
      case PackageType.LINGXI_06TRD:
        return 'purple'
      default:
        return 'default'
    }
  }

  return (
    <Container>
      <Header>
        <Flex align="center" gap={12}>
          <PackageIcon size={24} />
          <div>
            <Title>{pkg.name}</Title>
            <Subtitle>{pkg.path}</Subtitle>
          </div>
        </Flex>
        <Button onClick={onClose}>{t('common.close')}</Button>
      </Header>

      <Content>
        {/* General Information */}
        <Card title={t('files.package.general_info')} style={{ marginBottom: 16 }}>
          <Descriptions column={2} size="small">
            <Descriptions.Item label={t('files.name')}>{pkg.name}</Descriptions.Item>
            <Descriptions.Item label={t('files.package_type')}>
              <Tag color={getPackageTypeColor(pkg.packageType)}>{pkg.packageType}</Tag>
            </Descriptions.Item>
            <Descriptions.Item label={t('files.version')}>{pkg.version}</Descriptions.Item>
            <Descriptions.Item label={t('files.size')}>{formatFileSize(pkg.size)}</Descriptions.Item>
            <Descriptions.Item label={t('files.created_at')}>
              {dayjs(pkg.createdAt).format('YYYY-MM-DD HH:mm:ss')}
            </Descriptions.Item>
            <Descriptions.Item label={t('files.path')} span={2}>
              <Tooltip title={t('files.open_location')}>
                <Button type="link" size="small" onClick={handleOpenLocation} style={{ padding: 0 }}>
                  {pkg.path}
                </Button>
              </Tooltip>
            </Descriptions.Item>
          </Descriptions>
        </Card>

        {/* Package Metadata */}
        <Card title={t('files.package.metadata')} style={{ marginBottom: 16 }}>
          <Form form={form} layout="vertical">
            <Form.Item name="isPatch" label={t('files.patch')} valuePropName="checked">
              <Switch
                checkedChildren={t('files.patch')}
                unCheckedChildren={t('files.full')}
                onChange={handleAutoSave}
              />
            </Form.Item>
            <Form.Item name="components" label={t('files.package.components')}>
              <Select
                mode="tags"
                placeholder={t('files.package.components_placeholder')}
                style={{ width: '100%' }}
                onBlur={handleAutoSave}
                onInputKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    setTimeout(() => handleAutoSave(), 0)
                  }
                }}
              />
            </Form.Item>
            <Form.Item name="description" label={t('files.package.description')}>
              <Input.TextArea
                placeholder={t('files.package.description_placeholder')}
                rows={3}
                maxLength={500}
                showCount
                onBlur={handleAutoSave}
              />
            </Form.Item>
            <Form.Item name="tags" label={t('files.package.tags')}>
              <Select
                mode="tags"
                placeholder={t('files.package.tags_placeholder')}
                style={{ width: '100%' }}
                onBlur={handleAutoSave}
                onInputKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    setTimeout(() => handleAutoSave(), 0)
                  }
                }}
              />
            </Form.Item>
          </Form>
        </Card>

        {/* Prompt Card - Only shown when showPrompt is true */}
        {showPrompt && (
          <Card style={{ marginBottom: 16, backgroundColor: '#f0f7ff', border: '1px solid #91caff' }}>
            <Flex justify="space-between" align="center">
              <div style={{ flex: 1, fontWeight: 'bold', fontSize: '16px' }}>{promptText}</div>
              <Flex gap={8}>
                <Button type="text" icon={<CopyOutlined />} onClick={handleCopyPrompt} title={t('common.copy')} />
                <Button
                  type="text"
                  icon={<CloseOutlined />}
                  onClick={() => setShowPrompt(false)}
                  title={t('common.close')}
                />
              </Flex>
            </Flex>
            <div style={{ marginTop: 8, fontSize: '14px', color: '#666' }}>
              {t('files.package.prompt_hint') || '您可以到聊天窗口使用该提示词'}
            </div>
          </Card>
        )}

        {/* Actions */}
        <Card title={t('files.actions')}>
          <Flex gap={12} wrap="wrap">
            <Button icon={<FolderOpenOutlined />} onClick={handleOpenLocation}>
              {t('files.open_location')}
            </Button>
            <Button icon={<UploadOutlined />} onClick={handleUploadToDevice} loading={loading}>
              {t('files.package.upload_to_device')}
            </Button>
            <Button icon={<UploadOutlined />} onClick={handleUploadToServer} loading={isHttpUploading}>
              {t('files.package.upload_to_server')}
            </Button>
            <Popconfirm
              title={t('files.delete.title')}
              description={t('files.delete.content')}
              okText={t('common.confirm')}
              cancelText={t('common.cancel')}
              onConfirm={handleDelete}
              icon={<ExclamationCircleOutlined style={{ color: 'red' }} />}>
              <Button danger icon={<DeleteOutlined />} loading={loading}>
                {t('common.delete')}
              </Button>
            </Popconfirm>
          </Flex>
          {uploadTask && (
            <div style={{ marginTop: 16 }}>
              <Flex justify="space-between" align="center">
                <Flex align="center" gap={8}>
                  <div style={{ fontWeight: 600 }}>{t('files.package.upload_progress') || '上传状态'}</div>
                  <Tag color={uploadStatusColor[uploadTask.status]}>{uploadStatusText[uploadTask.status]}</Tag>
                </Flex>
                {(uploadTask.status === 'started' || uploadTask.status === 'progress') && (
                  <Button size="small" danger icon={<CloseOutlined />} onClick={() => cancelHttpUpload(uploadTask.uploadId)}>
                    {t('common.cancel')}
                  </Button>
                )}
              </Flex>
              {uploadTask.error && (
                <div style={{ marginTop: 6, color: '#ff4d4f', fontSize: 12 }}>{uploadTask.error}</div>
              )}
            </div>
          )}
        </Card>
      </Content>
    </Container>
  )
}

const Container = styled.div`
  display: flex;
  flex-direction: column;
  height: 100%;
  background-color: var(--color-background);
`

const Header = styled.div`
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 16px 24px;
  border-bottom: 0.5px solid var(--color-border);
  background-color: var(--color-background);
`

const Title = styled.h2`
  margin: 0;
  font-size: 18px;
  font-weight: 600;
  color: var(--color-text);
`

const Subtitle = styled.p`
  margin: 0;
  font-size: 12px;
  color: var(--color-text-secondary);
`

const Content = styled.div`
  flex: 1;
  padding: 24px;
  overflow-y: auto;
`

export default PackageDetailView

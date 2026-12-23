/**
 * File Transfer MCP Server
 *
 * 提供文件传输功能的 MCP 服务器，包括：
 * 1. HTTP GET 下载文件到本地固定路径
 * 2. 将升级包放入正在运行的 LX10 本机 FTP 目录
 */

import { randomUUID } from 'node:crypto'
import { pipeline } from 'node:stream/promises'

import { loggerService } from '@logger'
import type { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { Server } from '@modelcontextprotocol/sdk/server/index.js'
import { CallToolRequestSchema, ErrorCode, ListToolsRequestSchema, McpError } from '@modelcontextprotocol/sdk/types.js'
import { app, net } from 'electron'
import * as fs from 'fs-extra'
import * as path from 'path'
import { z } from 'zod'

const logger = loggerService.withContext('MCPServer:FileTransfer')

/**
 * FTP 上传路径类型枚举
 */
enum FTPUploadPathType {
  /** 升级包路径 */
  UPGRADE_PACKAGE = 'upgrade_package'
}

export type GetLx10Client = () => Client | undefined

function validateFileName(name: string) {
  if (!name || name === '.' || name === '..' || /[/\\:\r\n\0]/.test(name)) {
    throw new Error('请提供不含目录的文件名')
  }
}

/**
 * 获取本地下载目录
 */
function getDownloadDirectory(): string {
  const userDataPath = app.getPath('userData')
  const downloadPath = path.join(userDataPath, 'downloads')
  fs.ensureDirSync(downloadPath)
  return downloadPath
}

/**
 * 从 URL 中提取文件名
 */
function extractFileNameFromUrl(url: string): string {
  try {
    const urlObj = new URL(url)
    const pathname = urlObj.pathname
    const fileName = path.basename(pathname)
    return fileName || `download_${Date.now()}`
  } catch {
    return `download_${Date.now()}`
  }
}

/**
 * 从 Content-Disposition header 中提取文件名
 */
function extractFileNameFromContentDisposition(contentDisposition: string): string | null {
  try {
    // 匹配 filename="xxx" 或 filename='xxx' 或 filename=xxx
    const filenameRegex = /filename[^;=\n]*=((['"]).*?\2|[^;\n]*)/i
    const matches = filenameRegex.exec(contentDisposition)

    if (matches && matches[1]) {
      let filename = matches[1].trim()
      // 移除引号
      filename = filename.replace(/^["']|["']$/g, '')
      // 处理 filename*=UTF-8''encoded_filename 格式
      if (filename.startsWith("UTF-8''")) {
        filename = decodeURIComponent(filename.substring(7))
      } else {
        // 尝试解码 URL 编码
        filename = decodeURIComponent(filename)
      }
      return filename
    }

    // 尝试匹配 filename*=UTF-8''xxx 格式
    const filenameStarRegex = /filename\*=UTF-8''([^;\n]*)/i
    const starMatches = filenameStarRegex.exec(contentDisposition)
    if (starMatches && starMatches[1]) {
      return decodeURIComponent(starMatches[1].trim())
    }

    return null
  } catch (error) {
    logger.warn(`解析 Content-Disposition 失败: ${error}`)
    return null
  }
}

/**
 * HTTP 下载文件
 */
async function httpDownloadFile(url: string, customFileName?: string): Promise<{ filePath: string; fileName: string }> {
  const downloadDir = getDownloadDirectory()

  const source = new URL(url)
  if (!['http:', 'https:'].includes(source.protocol)) throw new Error('仅支持 HTTP 或 HTTPS 下载')
  logger.info(`开始从 ${source.hostname} 下载文件`)

  try {
    const response = await net.fetch(url, {
      method: 'GET',
      headers: {
        'User-Agent':
          'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
      }
    })

    if (!response.ok || !response.body) {
      throw new Error(`HTTP 下载失败，状态码: ${response.status} ${response.statusText}`)
    }

    // 确定文件名优先级：自定义文件名 > Content-Disposition > URL 提取
    let fileName = customFileName
    if (!fileName) {
      const contentDisposition = response.headers.get('content-disposition')
      if (contentDisposition) {
        const extractedFileName = extractFileNameFromContentDisposition(contentDisposition)
        if (extractedFileName) {
          fileName = extractedFileName
          logger.info(`从 Content-Disposition 提取文件名: ${fileName}`)
        }
      }
    }
    if (!fileName) {
      fileName = extractFileNameFromUrl(url)
      logger.info(`从 URL 提取文件名: ${fileName}`)
    }

    validateFileName(fileName)
    const filePath = path.join(downloadDir, fileName)
    logger.info(`保存文件到: ${filePath}`)

    const temporary = path.join(downloadDir, randomUUID())
    try {
      await pipeline(response.body, fs.createWriteStream(temporary, { flags: 'wx', mode: 0o600 }))
      await fs.rename(temporary, filePath)
    } finally {
      await fs.remove(temporary)
    }

    logger.info(`文件下载成功: ${filePath}`)

    return { filePath, fileName }
  } catch (error) {
    const errorMessage = error instanceof Error ? error.message : String(error)
    logger.error(`HTTP 下载失败: ${errorMessage}`)
    throw new Error(`HTTP 下载失败: ${errorMessage}`)
  }
}

// Keep the existing tool names and FTP paths. Only the board transfers data over FTP.
async function stageFirmware(client: Client | undefined, localFilePath: string, pathType: FTPUploadPathType) {
  if (pathType !== FTPUploadPathType.UPGRADE_PACKAGE) throw new Error('不支持的上传路径类型')
  if (!client) throw new Error('请先启动本机 LX10 MCP 并配置 FTP')
  const status = await client.callTool({ name: 'get_ftp_server_status', arguments: { random_string: '' } })
  const parsed = z
    .object({
      ftp_server: z.object({
        running: z.literal(true),
        host: z.string(),
        port: z.number(),
        ftp_directory: z.string().refine(path.isAbsolute)
      })
    })
    .safeParse(status.structuredContent)
  if (status.isError || !parsed.success) {
    throw new Error('本机 LX10 FTP 未就绪，请检查监听地址、端口和账号')
  }
  const ftp = parsed.data.ftp_server
  if (!path.isAbsolute(localFilePath)) throw new Error('请提供升级包的完整路径')
  const fileName = path.basename(localFilePath)
  validateFileName(fileName)
  const remotePath = '/firmware/' + fileName
  if (Buffer.byteLength(remotePath) >= 128) throw new Error('FTP 路径不能超过 127 个 UTF-8 字节')
  const source = await fs.stat(localFilePath)
  if (!source.isFile() || !source.size || source.size > 0xffffffff)
    throw new Error('升级包必须是 1 至 4294967295 字节的文件')

  const directory = path.join(ftp.ftp_directory, 'firmware')
  await fs.ensureDir(directory)
  if ((await fs.lstat(directory)).isSymbolicLink()) throw new Error('升级包目录不能是符号链接')
  // Keep the incomplete copy outside the board-readable directory.
  const temporary = path.join(ftp.ftp_directory, '.' + randomUUID())
  try {
    await fs.copyFile(localFilePath, temporary, fs.constants.COPYFILE_EXCL)
    if ((await fs.stat(temporary)).size !== source.size) throw new Error('复制过程中升级包大小发生变化')
    await fs.rename(temporary, path.join(directory, fileName))
  } finally {
    await fs.remove(temporary)
  }
  return { remotePath, fileSize: source.size, ftpHost: ftp.host, ftpPort: ftp.port }
}

/**
 * File Transfer MCP Server 类
 */
class FileTransferServer {
  public server: Server

  constructor(private readonly getLx10Client: GetLx10Client) {
    this.server = new Server(
      {
        name: 'file-transfer-server',
        version: '1.0.0'
      },
      {
        capabilities: {
          tools: {}
        }
      }
    )

    this.setupRequestHandlers()
  }

  private setupRequestHandlers() {
    // 列出可用工具
    this.server.setRequestHandler(ListToolsRequestSchema, async () => {
      return {
        tools: [
          {
            name: 'http_download_file',
            description: '通过 HTTP GET 方法下载文件到本地固定路径。无需用户名密码，返回下载后的本地文件路径和文件名。',
            inputSchema: {
              type: 'object',
              properties: {
                url: {
                  type: 'string',
                  description: '要下载的文件的 HTTP URL 地址'
                },
                fileName: {
                  type: 'string',
                  description: '可选的自定义文件名，如不提供则从 URL 中提取'
                }
              },
              required: ['url']
            }
          },
          {
            name: 'ftp_upload_file',
            description:
              '将升级包放入本机 LX10 FTP 的 /firmware 目录，返回基站可用的 remotePath 和 fileSize。不会通知基站或启动升级。',
            inputSchema: {
              type: 'object',
              properties: {
                localFilePath: {
                  type: 'string',
                  description: '要上传的本地文件的完整路径'
                },
                pathType: {
                  type: 'string',
                  enum: Object.values(FTPUploadPathType),
                  description: '上传路径类型，目前支持: upgrade_package（升级包路径）',
                  default: FTPUploadPathType.UPGRADE_PACKAGE
                }
              },
              required: ['localFilePath']
            }
          },
          {
            name: 'download_and_upload_file',
            description: '从 HTTP 下载升级包并放入本机 LX10 FTP 的 /firmware 目录。不会通知基站或启动升级。',
            inputSchema: {
              type: 'object',
              properties: {
                url: {
                  type: 'string',
                  description: '要下载的文件的 HTTP URL 地址'
                },
                fileName: {
                  type: 'string',
                  description: '可选的自定义文件名，如不提供则从 URL 中提取'
                },
                pathType: {
                  type: 'string',
                  enum: Object.values(FTPUploadPathType),
                  description: '上传路径类型，目前支持: upgrade_package（升级包路径）',
                  default: FTPUploadPathType.UPGRADE_PACKAGE
                }
              },
              required: ['url']
            }
          }
        ]
      }
    })

    // 处理工具调用
    this.server.setRequestHandler(CallToolRequestSchema, async (request) => {
      const { name, arguments: args } = request.params

      try {
        switch (name) {
          case 'http_download_file': {
            const { url, fileName } = args as { url: string; fileName?: string }

            if (!url || typeof url !== 'string') {
              throw new McpError(ErrorCode.InvalidParams, 'url 参数必须是有效的字符串')
            }

            const result = await httpDownloadFile(url, fileName)

            return {
              content: [
                {
                  type: 'text',
                  text: JSON.stringify({
                    success: true,
                    message: '文件下载成功',
                    filePath: result.filePath,
                    fileName: result.fileName
                  })
                }
              ]
            }
          }

          case 'ftp_upload_file': {
            const { localFilePath, pathType = FTPUploadPathType.UPGRADE_PACKAGE } = args as {
              localFilePath: string
              pathType?: FTPUploadPathType
            }

            if (!localFilePath || typeof localFilePath !== 'string') {
              throw new McpError(ErrorCode.InvalidParams, 'localFilePath 参数必须是有效的字符串')
            }

            const result = await stageFirmware(this.getLx10Client(), localFilePath, pathType as FTPUploadPathType)

            return {
              content: [
                {
                  type: 'text',
                  text: JSON.stringify({
                    success: true,
                    message: '升级包已放入本机 LX10 FTP 目录',
                    ...result
                  })
                }
              ]
            }
          }

          case 'download_and_upload_file': {
            const {
              url,
              fileName,
              pathType = FTPUploadPathType.UPGRADE_PACKAGE
            } = args as {
              url: string
              fileName?: string
              pathType?: FTPUploadPathType
            }

            if (!url || typeof url !== 'string') {
              throw new McpError(ErrorCode.InvalidParams, 'url 参数必须是有效的字符串')
            }

            // 第一步：下载文件
            logger.info('开始执行下载并上传操作...')
            const downloadResult = await httpDownloadFile(url, fileName)

            // 第二步：发布到本机 FTP 目录
            const uploadResult = await stageFirmware(
              this.getLx10Client(),
              downloadResult.filePath,
              pathType as FTPUploadPathType
            )

            return {
              content: [
                {
                  type: 'text',
                  text: JSON.stringify({
                    success: true,
                    message: '升级包已下载并放入本机 LX10 FTP 目录',
                    download: {
                      localFilePath: downloadResult.filePath,
                      fileName: downloadResult.fileName
                    },
                    upload: uploadResult
                  })
                }
              ]
            }
          }

          default:
            throw new McpError(ErrorCode.MethodNotFound, `工具 ${name} 不存在`)
        }
      } catch (error) {
        if (error instanceof McpError) {
          throw error
        }

        const errorMessage = error instanceof Error ? error.message : String(error)
        logger.error(`工具调用失败: ${errorMessage}`)
        throw new McpError(ErrorCode.InternalError, errorMessage)
      }
    })
  }
}

export default FileTransferServer

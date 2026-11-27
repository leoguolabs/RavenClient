// Stage the native stdio server for development and electron-builder.
const { execFileSync } = require('node:child_process')
const path = require('node:path')

function prepareLx10(target = `${process.platform}-${process.arch}`) {
  const root = path.resolve(__dirname, '..')
  const destination = path.join(root, 'local', 'lx10', target)
  const python = process.env.RAVEN_LX10_BUILD_PYTHON || (process.platform === 'win32' ? 'python' : 'python3')
  execFileSync(
    python,
    [
      path.join(root, 'src/main/mcpServers/lx10/build_desktop_bundle.py'),
      '--prepare-builtin',
      destination,
      '--target',
      target
    ],
    { stdio: 'inherit' }
  )
  return destination
}

module.exports = { prepareLx10 }
if (require.main === module) prepareLx10()

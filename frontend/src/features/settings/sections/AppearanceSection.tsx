import { useRef, useState, type CSSProperties } from 'react'
import { ImagePlus, Play, RotateCcw, Trash2 } from 'lucide-react'
import { Button, LiquidSlider, SwitchField, toast } from '../../../ui'
import { useThemeStore, type ThemeMode } from '../../../stores/themeStore'
import { useShell } from '../../../app/shell/shellStore'
import { requestReplayFolioIntro } from '../../onboarding/maieutorCalligraphy'
import { uploadBackgroundImageStrict } from '../../../services/imageApi'
import { getApiErrorMessage, withAuthQuery } from '../../../services/apiClient'
import { Group, Row, Rows, settingsStyles as s } from '../SettingsDialog'
import themeTokens from '../../../design/tokens.css?raw'

// Use the workspace declarations rather than maintaining a second preview palette.
const warmTokens = themeTokens.match(/:root\s*\{([^}]+)\}/)?.[1] ?? ''
const darkTokens = themeTokens.match(/:root\[data-mx-theme='dark'\]\s*\{([^}]+)\}/)?.[1] ?? ''
function previewTokens(source: string): Record<string, string> {
  return Object.fromEntries(Object.entries({ side: 'sunken', canvas: 'canvas', text: 'text', ink: 'ink' }).map(([key, token]) => [
    `--p-${key}`, source.match(new RegExp(`--mx-${token}:\\s*([^;]+);`))?.[1]?.trim()
      ?? warmTokens.match(new RegExp(`--mx-${token}:\\s*([^;]+);`))?.[1]?.trim() ?? `var(--mx-${token})`,
  ]))
}
const warmPreview = previewTokens(warmTokens)
const darkPreview = previewTokens(darkTokens)
const THEMES: Array<{ value: ThemeMode; label: string; preview: Record<string, string> }> = [
  { value: 'warm', label: '浅色', preview: warmPreview },
  { value: 'dark', label: '深色', preview: darkPreview },
  {
    value: 'system',
    label: '跟随系统',
    preview: Object.fromEntries(Object.keys(warmPreview).map(key => [
      key, `linear-gradient(135deg,${warmPreview[key]} 50%,${darkPreview[key]} 50%)`,
    ])),
  },
]

export function AppearanceSection() {
  const { mode, setMode, bgImage, bgOpacity, setBgImage, setBgOpacity, resetToDefault } = useThemeStore()
  const showAllNav = useShell(st => st.showAllNav)
  const setShowAllNav = useShell(st => st.setShowAllNav)
  const [uploading, setUploading] = useState(false)
  const fileRef = useRef<HTMLInputElement | null>(null)

  const upload = async (file: File) => {
    if (!file.type.startsWith('image/')) {
      toast.warning('请选择图片文件')
      return
    }
    setUploading(true)
    try {
      const res = await uploadBackgroundImageStrict(file)
      setBgImage(res.raw_url)
      toast.success('背景图已更新')
    } catch (e) {
      toast.error(getApiErrorMessage(e, '背景图上传失败'))
    } finally {
      setUploading(false)
    }
  }

  return (
    <>
      <Group title="主题">
        <div className={s.themes} role="radiogroup" aria-label="主题">
          {THEMES.map(t => (
            <button key={t.value} type="button" role="radio" aria-checked={mode === t.value} className={s.theme} onClick={() => setMode(t.value, { animate: true })}>
              <span className={s.themePreview} style={t.preview as CSSProperties} aria-hidden>
                <span />
                <span />
              </span>
              <span className={s.themeLabel}>{t.label}</span>
            </button>
          ))}
        </div>
      </Group>

      <Group title="背景图" desc="在工作区铺一张低透明度的图片。建议选择安静、低对比的照片，避免影响阅读。">
        <Rows>
          <Row label={bgImage ? '当前背景' : '未设置背景'} hint={bgImage ? '可以随时更换或移除' : '支持 PNG、JPG、WebP'}>
            {bgImage && <span className={s.bgPreview} style={{ backgroundImage: `url("${withAuthQuery(bgImage)}")` }} aria-hidden />}
            <input
              ref={fileRef}
              type="file"
              accept="image/*"
              hidden
              onChange={e => {
                const f = e.target.files?.[0]
                if (f) void upload(f)
                e.target.value = ''
              }}
            />
            <Button size="sm" icon={<ImagePlus />} loading={uploading} onClick={() => fileRef.current?.click()}>
              {bgImage ? '更换' : '上传图片'}
            </Button>
            {bgImage && (
              <Button size="sm" variant="ghost" icon={<Trash2 />} onClick={() => setBgImage(null)}>
                移除
              </Button>
            )}
          </Row>
          {bgImage && (
            <Row label="透明度" hint={`${Math.round(bgOpacity * 100)}%`}>
              <div style={{ width: 200 }}>
                <LiquidSlider ariaLabel="背景透明度" min={5} max={40} step={1} value={Math.round(bgOpacity * 100)} onValueChange={v => setBgOpacity(v / 100)} />
              </div>
            </Row>
          )}
        </Rows>
      </Group>

      <Group title="侧边栏导航">
        <SwitchField
          label="显示全部菜单"
          description="默认精简为 4 个核心入口（今天 / 学习 / 资料 / 复习），开启后直接展开番茄钟、计划与洞察工具。"
          checked={showAllNav}
          onCheckedChange={setShowAllNav}
        />
      </Group>

      <Group>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
          <Button
            variant="ghost"
            size="sm"
            icon={<Play />}
            onClick={() => {
              useShell.getState().closeSettings()
              requestReplayFolioIntro()
            }}
          >
            重播开场动画
          </Button>
          <Button variant="ghost" size="sm" icon={<RotateCcw />} onClick={resetToDefault}>
            恢复默认外观
          </Button>
        </div>
      </Group>
    </>
  )
}

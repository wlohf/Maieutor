import { useState } from 'react'
import { IconButton, Popover, Segmented } from './index'
import {
  DEFAULT_READING_PREFS,
  type ReadingMeasure,
  type ReadingPrefs,
  type ReadingSize,
  type ReadingVoice,
} from './useReadingPrefs'
import s from './readingChrome.module.css'

export function ReadingPrefsPopover({
  prefs,
  onChange,
  className,
}: {
  prefs: ReadingPrefs
  onChange: (patch: Partial<ReadingPrefs>) => void
  className?: string
}) {
  const [open, setOpen] = useState(false)
  const isDefault =
    prefs.voice === DEFAULT_READING_PREFS.voice
    && prefs.size === DEFAULT_READING_PREFS.size
    && prefs.measure === DEFAULT_READING_PREFS.measure

  return (
    <Popover
      open={open}
      onOpenChange={setOpen}
      align="end"
      width={256}
      trigger={
        <IconButton
          label="阅读排版设置"
          title="阅读排版设置"
          size="sm"
          className={className ? `${s.prefsTrigger} ${className}` : s.prefsTrigger}
          noTooltip
        >
          <span aria-hidden>Aa</span>
        </IconButton>
      }
    >
      <div className={s.prefsPanel}>
        <div className={s.prefsHeader}>
          <p className={s.prefsTitle}>阅读排版</p>
          {!isDefault && (
            <button
              type="button"
              className={s.prefsReset}
              onClick={() => onChange(DEFAULT_READING_PREFS)}
            >
              恢复默认
            </button>
          )}
        </div>

        <div className={s.prefsRow}>
          <span className={s.prefsLabel}>字体风格</span>
          <Segmented<ReadingVoice>
            size="sm"
            ariaLabel="字体风格"
            value={prefs.voice}
            onChange={voice => onChange({ voice })}
            options={[
              { value: 'sans', label: '无衬线' },
              { value: 'serif', label: '书卷衬线' },
            ]}
          />
        </div>

        <div className={s.prefsRow}>
          <span className={s.prefsLabel}>字号大小</span>
          <Segmented<ReadingSize>
            size="sm"
            ariaLabel="字号大小"
            value={prefs.size}
            onChange={size => onChange({ size })}
            options={[
              { value: 'sm', label: '偏小' },
              { value: 'md', label: '标准' },
              { value: 'lg', label: '舒适大' },
            ]}
          />
        </div>

        <div className={s.prefsRow}>
          <span className={s.prefsLabel}>版心宽度</span>
          <Segmented<ReadingMeasure>
            size="sm"
            ariaLabel="版心宽度"
            value={prefs.measure}
            onChange={measure => onChange({ measure })}
            options={[
              { value: 'narrow', label: '窄栏' },
              { value: 'normal', label: '标准' },
              { value: 'wide', label: '宽幅' },
            ]}
          />
        </div>
      </div>
    </Popover>
  )
}

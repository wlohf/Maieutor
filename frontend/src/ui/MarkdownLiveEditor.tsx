import { forwardRef, useEffect, useImperativeHandle, useRef } from 'react'
import ToastUIEditor from '@toast-ui/editor'
import { toEditorMarkdown, fromEditorMarkdown, taskMarkerRule, taskMarkerDOM } from '../lib/editorTaskMarkers'
import { createObsidianLivePlugin, type ObsidianLiveHelpers } from './obsidianLivePlugin'
import { toast } from './toast'
import '@toast-ui/editor/dist/toastui-editor.css'
import './MarkdownLiveEditor.css'
import 'katex/dist/katex.min.css'
import './markdownEditor.css'

const UPLOAD_PLACEHOLDER_BASE = '![上传中…](uploading)'

function buildPlaceholderRegex(placeholder: string): RegExp {
  const pattern = Array.from(placeholder)
    .map(ch => {
      const escaped = ch.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
      return /^[!\[\]()\-_#*`~]$/.test(ch) ? `\\\\?${escaped}` : escaped
    })
    .join('')
  return new RegExp(pattern)
}

type ImageHookCallback = (url: string, text?: string) => void

type ToastEditorInstance = {
  on: (type: string, handler: (...args: any[]) => void) => void
  exec: (name: string, payload?: Record<string, any>) => void
  destroy: () => void
  getMarkdown: () => string
  getSelection: () => [number, number]
  getSelectedText: (start?: number, end?: number) => string
  getRangeInfoOfNode: (pos?: number) => { range: [number, number] | any; type: string }
  setMarkdown: (markdown: string, cursorToEnd?: boolean) => void
  setPlaceholder: (placeholder: string) => void
  setHeight: (height: string) => void
  setMinHeight: (height: string) => void
  focus: () => void
  insertText: (text: string) => void
  setSelection: (start: number, end?: number) => void
  replaceSelection: (text: string, start?: number, end?: number) => void
  addHook: (type: string, handler: (blob: Blob | File, callback: ImageHookCallback) => void) => void
  removeHook: (type: string) => void
}

export interface MarkdownLiveEditorImageResult {
  url?: string
  markdown?: string
  alt?: string
}

export interface MarkdownLiveEditorProps {
  value: string
  onChange: (next: string) => void
  placeholder?: string
  height?: string
  compact?: boolean
  showToolbar?: boolean
  className?: string
  resolveImageSrc?: (src: string) => string
  onUploadImage?: (file: File) => Promise<MarkdownLiveEditorImageResult | null>
}

export interface MarkdownLiveEditorHandle {
  focus: () => void
  insertText: (text: string) => void
  setMarkdown: (text: string) => void
  getMarkdown: () => string
  getSelectedText: () => string
}

export const MarkdownLiveEditor = forwardRef<MarkdownLiveEditorHandle, MarkdownLiveEditorProps>(
  function MarkdownLiveEditor(
    {
      value,
      onChange,
      placeholder = '输入 Markdown 内容...',
      height = '420px',
      compact = false,
      showToolbar = false,
      className,
      resolveImageSrc,
      onUploadImage,
    },
    ref,
  ) {
    const mountRef = useRef<HTMLDivElement | null>(null)
    const editorRef = useRef<ToastEditorInstance | null>(null)
    const unmountedRef = useRef(false)
    const uploadSeqRef = useRef(0)
    const syncingRef = useRef(false)
    const lastPropValueRef = useRef(value || '')
    const lastNormalizedRef = useRef('')
    const onChangeRef = useRef(onChange)
    const onUploadImageRef = useRef(onUploadImage)
    const resolveImageSrcRef = useRef(resolveImageSrc)
    const liveHelpersRef = useRef<ObsidianLiveHelpers | null>(null)

    useEffect(() => {
      onChangeRef.current = onChange
    }, [onChange])

    useEffect(() => {
      onUploadImageRef.current = onUploadImage
    }, [onUploadImage])

    useEffect(() => {
      resolveImageSrcRef.current = resolveImageSrc
    }, [resolveImageSrc])

    useEffect(() => {
      unmountedRef.current = false
      if (!mountRef.current || editorRef.current) return

      const options = {
        el: mountRef.current,
        height,
        minHeight: height,
        initialValue: toEditorMarkdown(value || ''),
        widgetRules: [{ rule: taskMarkerRule, toDOM: taskMarkerDOM }],
        plugins: [
          createObsidianLivePlugin({
            getResolveImageSrc: () => resolveImageSrcRef.current,
            onRegisterHelpers: helpers => {
              liveHelpersRef.current = helpers
            },
          }),
        ],
        initialEditType: 'wysiwyg',
        hideModeSwitch: true,
        previewStyle: 'vertical',
        placeholder,
        usageStatistics: false,
        autofocus: false,
        toolbarItems: showToolbar
          ? compact
            ? [
                ['heading', 'bold', 'italic'],
                ['ul', 'ol', 'task'],
                ['image', 'code'],
              ]
            : [
                ['heading', 'bold', 'italic', 'strike'],
                ['hr', 'quote'],
                ['ul', 'ol', 'task'],
                ['table', 'image', 'link'],
                ['code', 'codeblock'],
              ]
          : [],
      }

      const editor = new ToastUIEditor(options as any) as ToastEditorInstance
      lastPropValueRef.current = value || ''
      lastNormalizedRef.current = fromEditorMarkdown(editor.getMarkdown())
      const tryConvertTaskShortcut = () => {
        const [from, to] = editor.getSelection()
        if (from !== to) return false

        const nodeInfo = editor.getRangeInfoOfNode(from)
        const range = nodeInfo?.range
        if (!nodeInfo || !Array.isArray(range) || range.length !== 2) return false

        const [lineStart, lineEnd] = range as [number, number]
        const lineText = editor.getSelectedText(lineStart, lineEnd)
        const matched = lineText.match(/^\s*[-*+]\s\[[ xX]\]\s*(.*)$/)
        if (!matched) return false

        const taskText = matched[1] || ''
        editor.replaceSelection(taskText, lineStart, lineEnd)
        editor.setSelection(lineStart)
        editor.exec('taskList')
        return true
      }

      editor.on('change', () => {
        if (syncingRef.current || unmountedRef.current || editorRef.current !== editor) return
        if (tryConvertTaskShortcut()) return
        const nextMd = fromEditorMarkdown(editor.getMarkdown())
        if (nextMd === lastNormalizedRef.current) return
        lastNormalizedRef.current = nextMd
        lastPropValueRef.current = nextMd
        onChangeRef.current(nextMd)
      })
      let keyupTimer: number | null = null
      editor.on('keyup', (_editorType: string, ev: KeyboardEvent) => {
        if (![']', ' ', 'Enter'].includes(ev.key)) return
        if (keyupTimer !== null) window.clearTimeout(keyupTimer)
        keyupTimer = window.setTimeout(() => {
          keyupTimer = null
          if (unmountedRef.current || editorRef.current !== editor) return
          tryConvertTaskShortcut()
        }, 0)
      })

      editorRef.current = editor
      return () => {
        unmountedRef.current = true
        if (keyupTimer !== null) {
          window.clearTimeout(keyupTimer)
          keyupTimer = null
        }
        editor.destroy()
        editorRef.current = null
      }
    }, [])

    useEffect(() => {
      const editor = editorRef.current
      if (!editor) return

      editor.removeHook('addImageBlobHook')
      editor.addHook('addImageBlobHook', (blob: Blob | File, callback: ImageHookCallback) => {
        if (unmountedRef.current || editorRef.current !== editor) return
        const source = blob instanceof File
          ? blob
          : new File([blob], `image-${Date.now()}.png`, { type: blob.type || 'image/png' })

        if (!onUploadImageRef.current) {
          const reader = new FileReader()
          reader.onload = () => {
            if (unmountedRef.current || editorRef.current !== editor) return
            if (typeof reader.result === 'string') {
              callback(reader.result, source.name || 'image')
            }
          }
          reader.readAsDataURL(source)
          return
        }

        const currentBeforeInsert = fromEditorMarkdown(editor.getMarkdown())
        const placeholderText = buildPlaceholderRegex(UPLOAD_PLACEHOLDER_BASE).test(currentBeforeInsert)
          ? `![上传中…](uploading-${++uploadSeqRef.current})`
          : UPLOAD_PLACEHOLDER_BASE
        const placeholderRe = buildPlaceholderRegex(placeholderText)

        syncingRef.current = true
        try {
          editor.insertText(placeholderText)
          lastNormalizedRef.current = fromEditorMarkdown(editor.getMarkdown())
        } finally {
          syncingRef.current = false
        }

        const applyEditorMarkdown = (nextMd: string, notifyIfUnchanged = false) => {
          if (unmountedRef.current || editorRef.current !== editor) return
          syncingRef.current = true
          try {
            editor.setMarkdown(toEditorMarkdown(nextMd), false)
            const normalized = fromEditorMarkdown(editor.getMarkdown())
            const changed = normalized !== lastPropValueRef.current
            lastNormalizedRef.current = normalized
            lastPropValueRef.current = normalized
            if (changed || notifyIfUnchanged) {
              onChangeRef.current(normalized)
            }
          } finally {
            syncingRef.current = false
          }
        }

        const revertPlaceholder = () => {
          if (unmountedRef.current || editorRef.current !== editor) return
          const currentMd = fromEditorMarkdown(editor.getMarkdown())
          const restoredMd = currentMd.replace(placeholderRe, '')
          applyEditorMarkdown(restoredMd, false)
        }

        void (async () => {
          try {
            const result = await onUploadImageRef.current?.(source)
            if (unmountedRef.current || editorRef.current !== editor) return
            if (!result || (!result.markdown && !result.url)) {
              revertPlaceholder()
              toast.error('图片上传失败')
              return
            }
            const alt = (result.alt || source.name || 'image').replace(/[\[\]]/g, '')
            const imageMarkdown = result.markdown?.trim() || `![${alt}](${result.url})`
            const currentMd = fromEditorMarkdown(editor.getMarkdown())
            const nextMd = placeholderRe.test(currentMd)
              ? currentMd.replace(placeholderRe, () => imageMarkdown)
              : currentMd
                ? `${currentMd}\n${imageMarkdown}`
                : imageMarkdown
            applyEditorMarkdown(nextMd, true)
          } catch {
            if (unmountedRef.current || editorRef.current !== editor) return
            revertPlaceholder()
            toast.error('图片上传失败')
          }
        })()
      })
    }, [onUploadImage])

    useEffect(() => {
      const editor = editorRef.current
      if (!editor) return
      const nextVal = value || ''
      if (nextVal === lastPropValueRef.current || fromEditorMarkdown(editor.getMarkdown()) === nextVal) return
      syncingRef.current = true
      // Keep the cursor (and the page scroll) where it is when syncing from outside.
      editor.setMarkdown(toEditorMarkdown(nextVal), false)
      lastPropValueRef.current = nextVal
      lastNormalizedRef.current = fromEditorMarkdown(editor.getMarkdown())
      syncingRef.current = false
    }, [value])

    useEffect(() => {
      const editor = editorRef.current
      if (!editor) return
      editor.setPlaceholder(placeholder)
    }, [placeholder])

    useEffect(() => {
      const editor = editorRef.current
      if (!editor) return
      editor.setHeight(height)
      editor.setMinHeight(height)
    }, [height])

    useImperativeHandle(
      ref,
      () => ({
        focus: () => {
          if (liveHelpersRef.current?.ensureEditableFocus()) return
          editorRef.current?.focus()
        },
        insertText: (text: string) => {
          editorRef.current?.insertText(text)
        },
        setMarkdown: (text: string) => {
          editorRef.current?.setMarkdown(toEditorMarkdown(text || ''), false)
        },
        getMarkdown: () => fromEditorMarkdown(editorRef.current?.getMarkdown() || ''),
        getSelectedText: () => fromEditorMarkdown(editorRef.current?.getSelectedText() || ''),
      }),
      [],
    )

    return (
      <div
        className={`markdown-live-editor ${className || ''}`}
        data-compact={compact ? 'true' : undefined}
        data-no-toolbar={!showToolbar ? 'true' : undefined}
        ref={mountRef}
      />
    )
  },
)

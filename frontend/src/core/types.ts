import type { components } from '../api/generated'

export type Doc = components['schemas']['Doc']
export type Page = components['schemas']['Page']
export type Element = Page['elements'][number]
export type Block = components['schemas']['Block']
export type Run = components['schemas']['Run']
export type CommandRequest = components['schemas']['CommandRequest']
export type Operation = CommandRequest['operations'][number]
export type ExportJob = components['schemas']['ExportView']
export type DeckSummary = components['schemas']['DeckSummary']
export type HistoryEntry = components['schemas']['HistoryEntry']
export interface Frame { x: number; y: number; w: number; h: number }
export interface Slot { frame: Frame; fontSizePt: number; lineHeight: number; paragraphAfterPx?: number; cellPaddingPx?: number; align?: 'left'|'center'|'right' }
export interface Theme { background: string; text: string; accent: string; muted: string; surface: string; highlight: string; warning: string; tableHeaderText: string; tableStripe: string; tableBorder: string }
export interface TemplateSummary { id: string; name: string; description: string }
type Visibility = 'always'|'question'|'answer'
export interface AnimationPreset {
  initialVisibility: Visibility[]; revealedVisibility: Visibility[]
  trigger: 'click'; effect: 'instant'; durationMs: 0; delayMs: 0; pptxMode: 'expanded-slides'
}
export type Decoration =
  | { kind: 'shape'; id: string; preset: 'rect'|'roundRect'|'ellipse'; frame: Frame; fill: string; radiusPx: number }
  | { kind: 'image'; id: string; frame: Frame; assetId: string; fit: 'contain'|'cover' }
  | { kind: 'text'; id: string; frame: Frame; fontSizePt: number; lineHeight: number; color: string; content: 'subject-grade'|'page-number'|'literal'; text: string; align: 'left'|'center'|'right' }
export interface Catalog {
  id: string; name: string; description: string; defaultTemplateId: string; templates: TemplateSummary[]
  engineVersion: string; fingerprint: string; fontFamily: string
  canvas: { widthPx: 1280; heightPx: 720; cssPxPerInch: 96 }
  palette: Theme; layouts: Record<string, Record<string, Slot>>
  compactStyles: Record<string, Omit<Slot, 'frame'>>
  freeElementStyle: Omit<Slot, 'frame'>; classroomMinimumFontSizePt: number
  tones: Record<string, { color: string; backgroundColor?: string }>
  decorations: Record<string, Decoration[]>
  layoutRoles: Record<string, string>
  layoutAnimations: Record<string, string>
  animations: { presets: Record<string, AnimationPreset> }
  assets: Record<string, { id: string; sha256: string; mediaType: string; alt: string; url: string }>
}
export interface Diagnostic { code: string; elementId: string; pageId: string; message: string; severity: 'error' | 'warning'; measuredWidthPx?: number; measuredHeightPx?: number; allowedWidthPx?: number; allowedHeightPx?: number }
export interface MeasuredElement {
  id: string; frame: Frame; fontSizePt: number; lineHeightPx: number
  color: string; contentWidth: number; contentHeight: number
  blocks: { lines: Run[][]; paragraphAfterPx: number }[]
  cellPaddingPx?: number
  align?: 'left'|'center'|'right'
}
export interface PageSnapshot { pageId: string; elements: MeasuredElement[]; decorations: {id: string; lines: string[]}[]; diagnostics: Diagnostic[] }

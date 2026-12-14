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
export interface Theme { name: string; background: string; text: string; accent: string; muted: string; surface: string }
export interface Catalog {
  version: string; engineVersion: string; fingerprint: string; fontFamily: string
  themes: Record<string, Theme>; layouts: Record<string, Record<string, Slot>>
  compactStyles?: Record<string, Omit<Slot, 'frame'>>
  themeLayouts?: Record<string, Record<string, Record<string, Slot>>>
  tones?: Record<string, Record<string, { color?: string; backgroundColor?: string }>>
  decorations?: Record<string, Record<string, {preset: 'rect'|'roundRect'|'ellipse';frame:Frame;fill:string}[]>>
  templates?: {id: string; name: string}[]
}
export interface Diagnostic { code: string; elementId: string; pageId: string; message: string; severity: 'error' | 'warning'; measuredWidthPx?: number; measuredHeightPx?: number; allowedWidthPx?: number; allowedHeightPx?: number }
export interface MeasuredElement {
  id: string; frame: Frame; fontSizePt: number; lineHeightPx: number
  color: string; contentWidth: number; contentHeight: number
  blocks: { lines: Run[][]; paragraphAfterPx: number }[]
  cellPaddingPx?: number
  align?: 'left'|'center'|'right'
}
export interface PageSnapshot { pageId: string; elements: MeasuredElement[]; diagnostics: Diagnostic[] }

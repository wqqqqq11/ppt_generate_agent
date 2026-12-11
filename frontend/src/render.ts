import { measureSlide, renderSlide, waitForSlide } from './core/rendering'
import type { Catalog, Doc } from './core/types'

declare global {
  interface Window {
    renderCourseware: (input: { doc: Doc; catalog: Catalog; assets: Record<string,string>; inputHash: string }) => Promise<unknown>
  }
}
window.renderCourseware = async ({ doc, catalog, assets, inputHash }) => {
  const root = document.querySelector<HTMLElement>('#render-root')!
  root.replaceChildren()
  const pages = []
  for (const page of doc.pages) {
    const host = document.createElement('section')
    root.append(host)
    const slide = renderSlide(host, page, doc, catalog, assets)
    await waitForSlide(slide)
    pages.push(measureSlide(slide, page, doc, catalog))
  }
  return { inputHash, docId: doc.docId, revision: doc.revision, engineVersion: catalog.engineVersion, definitionsFingerprint: catalog.fingerprint, pages }
}

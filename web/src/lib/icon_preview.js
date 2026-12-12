import { h } from "./dom.js"

// An icon set's pictures and card colours, kept in step with its select (settings page and setup wizard).
export function iconPreview(field, select) {
  const preview = h("div.icon-preview", { "aria-live": "polite" })
  const show = () => {
    const option = field.options.find((item) => item.value === select.value)
    if (!option) return preview.replaceChildren()
    preview.replaceChildren(
      h("div.icon-preview__icons", {}, (option.icons || []).map((name) => h("img", { alt: name, title: name, loading: "lazy",
        width: 48, height: 48, src: `/server/mooncord/icon?set=${encodeURIComponent(option.value)}&name=${encodeURIComponent(name)}` }))),
      h("div.icon-preview__colours", {}, (option.colours || []).map((colour) => h("span.colour", {},
        h("span.colour__swatch", { style: `background:${colour.colour}` }), colour.label))))
  }
  select.addEventListener("change", show)
  show()
  return preview
}

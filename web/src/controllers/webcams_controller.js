import { Controller } from "@hotwired/stimulus"
import { h, icon } from "../lib/dom.js"

// The webcams in the Webcam snapshot card: Moonraker's own list (Mainsail and Fluidd show and edit the same),
// changed through its API. Mooncord hears about every change and takes its pictures from the new settings.
// Webcams from moonraker.conf cannot be changed through the API: they are shown, not edited.
const API = "/server/webcams"
const SERVICES = [
  ["mjpegstreamer", "MJPEG stream"], ["mjpegstreamer-adaptive", "Adaptive MJPEG"], ["uv4l-mjpeg", "UV4L MJPEG"],
  ["ipstream", "IP camera"], ["hlsstream", "HLS stream"], ["jmuxer-stream", "jmuxer (raw H.264)"],
  ["webrtc-camerastreamer", "WebRTC (camera-streamer)"], ["webrtc-go2rtc", "WebRTC (go2rtc)"],
  ["webrtc-mediamtx", "WebRTC (MediaMTX)"], ["webrtc-janus", "WebRTC (Janus)"], ["iframe", "Web page (iframe)"],
]
const serviceLabel = (value) => SERVICES.find(([key]) => key === value)?.[1] || value || "Unknown"

async function moonraker(method, path, body) {
  const response = await fetch(`${API}/${path}`, { method, cache: "no-store",
    headers: { Accept: "application/json", ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined })
  let json = {}
  try {
    json = await response.json()
  } catch {
    // an answer without JSON: its status says enough
  }
  if (response.status === 401 || response.status === 403) throw new Error("Moonraker asked for a login.")
  if (!response.ok) throw new Error(json.error?.message || `Moonraker answered ${response.status} for ${API}/${path.split("?")[0]}.`)
  return json.result ?? json
}

// How a picture is shown turned and mirrored like the webcam is set up. The boxes are 16:9: a picture turned
// a quarter is made smaller so it still fits.
export function camTransform(cam) {
  const turn = ((Number(cam.rotation) || 0) % 360 + 360) % 360
  const parts = [`rotate(${turn}deg)`]
  if (turn === 90 || turn === 270) parts.push("scale(0.5625)")
  parts.push(`scale(${cam.flip_horizontal ? -1 : 1}, ${cam.flip_vertical ? -1 : 1})`)
  return parts.join(" ")
}

function picture(cam, url) {
  const box = h("div.cam-picture")
  const fresh = (address) => address ? `${address}${address.includes("?") ? "&" : "?"}t=${Date.now()}` : ""
  const show = (address) => {
    box.classList.remove("is-broken")
    if (!address) {
      box.replaceChildren(h("span.cam-picture__none", {}, icon("camera"), "No snapshot URL"))
      return
    }
    const img = h("img", { src: fresh(address), alt: "", loading: "lazy", style: `transform:${camTransform(cam)}`,
      onerror: () => box.replaceChildren(h("span.cam-picture__none", {}, icon("alert"), "No picture at this address")) })
    box.replaceChildren(img)
  }
  show(url ?? cam.snapshot_url)
  box.reload = show
  box.turn = (next) => box.querySelector("img")?.style.setProperty("transform", camTransform(next))
  return box
}

export default class extends Controller {
  connect() {
    this.load()
  }

  disconnect() {
    this.dialog?.remove()
  }

  async load() {
    try {
      this.cams = (await moonraker("GET", "list")).webcams || []
      this.render()
    } catch (error) {
      this.element.replaceChildren(h("p.notice.notice--snapshot", { role: "alert" }, icon("alert"),
        h("span", {}, `The webcams could not be loaded: ${error.message}`)))
    }
  }

  toast(message, tone = "ok") {
    this.dispatch("toast", { detail: { message, tone } })
  }

  render() {
    this.element.replaceChildren(
      h("div.webcams__head", {}, h("span.server__label", {}, "Webcams"),
        h("span.field__help", {}, "The same list as in Mainsail and Fluidd.")),
      this.cams.length ? h("div.cams", {}, this.cams.map((cam) => this.row(cam)))
        : h("p.notice.notice--empty", {}, "Moonraker has no webcam yet."),
      h("button.button.button--outlined.webcams__add", { type: "button", onclick: () => this.edit() }, icon("plus"), "Add webcam"))
  }

  row(cam) {
    const fixed = cam.source === "config"
    const turned = [cam.rotation ? `Turned ${cam.rotation}°` : "", cam.flip_horizontal ? "Mirrored" : "",
      cam.flip_vertical ? "Upside down" : ""].filter(Boolean)
    return h(cam.enabled ? "div.cam" : "div.cam.is-off", {},
      picture(cam),
      h("div.cam__text", {},
        h("strong", {}, cam.name),
        h("span", {}, [serviceLabel(cam.service), ...turned].join(" · ")),
        h("span.mono.cam__url", { title: cam.snapshot_url }, cam.snapshot_url || "no snapshot URL"),
        h("span.cam__chips", {},
          cam.enabled ? null : h("span.chip", {}, "Off"),
          fixed ? h("span.chip", { title: "Set up in moonraker.conf: change it there" }, "moonraker.conf") : null)),
      fixed ? null : h("div.cam__actions", {},
        h("button.icon-button", { type: "button", title: "Turn by 90°", "aria-label": `Turn ${cam.name} by 90°`,
          onclick: () => this.quick(cam, { rotation: ((Number(cam.rotation) || 0) + 90) % 360 }) }, icon("rotate")),
        h("button.icon-button", { type: "button", title: "Mirror", "aria-label": `Mirror ${cam.name}`,
          onclick: () => this.quick(cam, { flip_horizontal: !cam.flip_horizontal }) }, icon("flip")),
        h("button.icon-button", { type: "button", title: "Change", "aria-label": `Change ${cam.name}`,
          onclick: () => this.edit(cam) }, icon("edit")),
        h("button.icon-button.icon-button--danger", { type: "button", title: "Remove", "aria-label": `Remove ${cam.name}`,
          onclick: () => this.remove(cam) }, icon("trash"))))
  }

  async quick(cam, change) {
    try {
      await moonraker("POST", "item", { uid: cam.uid, ...change })
      await this.load()
    } catch (error) {
      this.toast(error.message, "error")
    }
  }

  async remove(cam) {
    if (!confirm(`Remove the webcam ${cam.name}? Mainsail and Fluidd lose it too.`)) return
    try {
      await moonraker("DELETE", `item?uid=${encodeURIComponent(cam.uid)}`)
      this.toast(`${cam.name} removed.`)
      await this.load()
    } catch (error) {
      this.toast(error.message, "error")
    }
  }

  // -- the dialog: a new webcam, or changing one --------------------------------------------------------------

  edit(cam) {
    const draft = cam ? structuredClone(cam) : { name: "", enabled: true, service: "mjpegstreamer-adaptive",
      stream_url: "/webcam/?action=stream", snapshot_url: "/webcam/?action=snapshot", rotation: 0,
      flip_horizontal: false, flip_vertical: false, target_fps: 15, aspect_ratio: "16:9" }
    if (!cam) {  // the next free /webcamN/, like Mainsail and crowsnest count them
      const used = new Set(this.cams.map((item) => item.snapshot_url))
      for (let index = 1; index < 10; index++) {
        const folder = index === 1 ? "webcam" : `webcam${index}`
        if (!used.has(`/${folder}/?action=snapshot`)) {
          draft.stream_url = `/${folder}/?action=stream`
          draft.snapshot_url = `/${folder}/?action=snapshot`
          draft.name = index === 1 ? "printer" : `camera ${index}`
          break
        }
      }
    }
    this.dialog?.remove()
    this.dialog = h("dialog.wizard.wizard--cam", { "aria-labelledby": "cam-title", onclose: () => this.dialog?.remove(),
      onclick: (event) => { if (event.target === this.dialog) this.dialog.close() } })
    document.body.append(this.dialog)

    const preview = picture(draft)
    let timer
    const set = (key, value) => {
      draft[key] = value
      if (key === "snapshot_url") {
        clearTimeout(timer)
        timer = setTimeout(() => preview.reload(value.trim()), 500)
      }
      if (["rotation", "flip_horizontal", "flip_vertical"].includes(key)) preview.turn(draft)
    }
    const text = (key, label, help, attributes = {}) => h("label.wizard-field", {},
      h("span.field__label", {}, label),
      h("div.input", {}, h("input", { type: "text", value: draft[key] ?? "", spellcheck: "false", ...attributes,
        oninput: (event) => set(key, event.target.value) })),
      help ? h("span.field__help", {}, help) : null)
    const toggle = (key, label, help) => h("label.wizard-toggle", {},
      h("span.field__text", {}, h("span.field__label", {}, label), h("span.field__help", {}, help)),
      h("span.switch", {}, h("input", { type: "checkbox", role: "switch", checked: draft[key],
        onchange: (event) => set(key, event.target.checked) }), h("span.switch__track", {}, h("span.switch__thumb"))))
    const turns = h("div.segmented", { role: "radiogroup", "aria-label": "Turn" }, [0, 90, 180, 270].map((degrees) =>
      h(Number(draft.rotation) === degrees ? "button.segmented__item.is-on" : "button.segmented__item", {
        type: "button", role: "radio", "aria-checked": String(Number(draft.rotation) === degrees), onclick: (event) => {
          set("rotation", degrees)
          for (const item of turns.children) {
            item.classList.toggle("is-on", item === event.currentTarget)
            item.setAttribute("aria-checked", String(item === event.currentTarget))
          }
        } }, `${degrees}°`)))

    const error = h("p.wizard__error", { role: "alert", hidden: true })
    this.dialog.append(h("form.wizard__form", { method: "dialog", onsubmit: (event) => {
      event.preventDefault()
      this.save(cam, draft, error)
    } },
      h("header.wizard__head", {},
        h("h2.wizard__title", { id: "cam-title" }, cam ? `Change ${cam.name}` : "New webcam"),
        h("button.icon-button", { type: "button", "aria-label": "Close", onclick: () => this.dialog.close() }, icon("close"))),
      h("div.wizard__body", {},
        h("div.cam-editor__preview", {}, preview,
          h("button.button.button--text", { type: "button", onclick: () => preview.reload(draft.snapshot_url.trim()) },
            icon("refresh"), "Reload")),
        h("div.field-pair", {},
          text("name", "Name", "", { required: true, maxlength: 64, placeholder: "printer" }),
          h("label.wizard-field", {}, h("span.field__label", {}, "Service"),
            h("div.select", {}, h("select", { onchange: (event) => set("service", event.target.value) },
              SERVICES.map(([value, label]) => h("option", { value, selected: value === draft.service }, label)))),
            h("span.field__help", {}, "How Mainsail and Fluidd show the stream."))),
        text("snapshot_url", "Snapshot URL", "Mooncord's pictures come from here. A path like /webcam/?action=snapshot is on this printer.",
          { placeholder: "/webcam/?action=snapshot", class: "mono" }),
        text("stream_url", "Stream URL", "For the live view in Mainsail and Fluidd.", { required: true, placeholder: "/webcam/?action=stream", class: "mono" }),
        h("div.wizard-field", {}, h("span.field__label", {}, "Turn"), turns),
        toggle("flip_horizontal", "Mirror", "Left and right swapped."),
        toggle("flip_vertical", "Upside down", "Top and bottom swapped."),
        h("div.field-pair", {},
          h("label.wizard-field", {}, h("span.field__label", {}, "Frames per second"),
            h("div.input.input--unit", {}, h("input", { type: "number", min: 1, max: 120, value: draft.target_fps,
              oninput: (event) => set("target_fps", Number(event.target.value) || 15) }), h("span.input__unit", {}, "fps"))),
          h("label.wizard-field", {}, h("span.field__label", {}, "Shape"),
            h("div.select", {}, h("select", { onchange: (event) => set("aspect_ratio", event.target.value) },
              ["16:9", "4:3", "1:1"].map((ratio) => h("option", { value: ratio, selected: ratio === draft.aspect_ratio }, ratio)))))),
        toggle("enabled", "On", "Off: Mainsail, Fluidd and Mooncord leave it out.")),
      error,
      h("footer.wizard__foot", {},
        h("button.button.button--text", { type: "button", onclick: () => this.dialog.close() }, "Cancel"),
        h("button.button.button--filled", { type: "submit" }, icon("check"), cam ? "Save" : "Add"))))
    this.dialog.showModal?.()
    this.dialog.querySelector("input")?.focus({ preventScroll: true })
  }

  async save(cam, draft, error) {
    const fail = (message) => {
      error.textContent = message
      error.hidden = false
    }
    const name = draft.name.trim()
    if (!name) return fail("The webcam needs a name.")
    if (this.cams.some((item) => item.name === name && item.uid !== cam?.uid)) return fail(`There is a webcam called ${name} already.`)
    if (!draft.stream_url.trim()) return fail("Moonraker needs a stream URL.")
    const body = { name, enabled: draft.enabled, service: draft.service, stream_url: draft.stream_url.trim(),
      snapshot_url: draft.snapshot_url.trim(), rotation: Number(draft.rotation) || 0, flip_horizontal: draft.flip_horizontal,
      flip_vertical: draft.flip_vertical, target_fps: Number(draft.target_fps) || 15, aspect_ratio: draft.aspect_ratio }
    try {
      await moonraker("POST", "item", cam ? { uid: cam.uid, ...body } : body)
      this.dialog.close()
      this.toast(cam ? `${name} saved.` : `${name} added.`)
      await this.load()
    } catch (problem) {
      fail(problem.message)
    }
  }
}

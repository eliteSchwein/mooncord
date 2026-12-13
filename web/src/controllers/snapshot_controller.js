import { Controller } from "@hotwired/stimulus"
import { h, icon } from "../lib/dom.js"

// "Test" in the Webcam snapshot card: Mooncord takes a picture as it does for the status cards (with the
// commands before and after) and the card shows it, with which webcam, its size and how long it took.
export default class extends Controller {
  static targets = ["button", "result"]
  static values = { url: String }

  async take() {
    if (this.busy) return
    this.busy = true
    this.buttonTarget.classList.add("is-busy")
    this.resultTarget.hidden = false
    this.resultTarget.replaceChildren(h("div.snapshot-test__waiting", {}, h("span.spinner"),
      "Taking a picture… with commands before and after, this takes as long as they do."))
    await this.settled()
    try {
      const url = new URL(this.urlValue, location.href)
      if (this.webcam) url.searchParams.set("webcam", this.webcam)
      const response = await fetch(url, { headers: { Accept: "application/json" }, cache: "no-store" })
      if (!response.ok) throw new Error(`Moonraker answered ${response.status}.`)
      const body = await response.json()
      this.show(body.result ?? body)
    } catch (error) {
      this.show({ error: error.message })
    } finally {
      this.busy = false
      this.buttonTarget.classList.remove("is-busy")
    }
  }

  // The settings save themselves a moment after a change: the picture should use them.
  async settled() {
    const status = document.querySelector("[data-settings-target=status]")
    for (let waited = 0; waited < 5000 && (waited < 400 || status?.dataset.state === "saving"); waited += 100) {
      await new Promise((resolve) => setTimeout(resolve, 100))
    }
  }

  show(result) {
    const webcams = result.webcams || []
    const chooser = webcams.length > 1 ? h("div.select.snapshot-test__webcam", {},
      h("select", { "aria-label": "Webcam", onchange: (event) => {
        this.webcam = event.currentTarget.value
        this.take()
      } }, webcams.map((name) => h("option", { value: name, selected: name === result.webcam },
        name === result.active ? `${name} (on the cards)` : name)))) : null
    if (result.error) {
      this.resultTarget.replaceChildren(h("div.snapshot-test__bar", {}, chooser),
        h("p.notice.notice--snapshot", { role: "alert" }, icon("alert"), h("span", {}, result.error)))
      return
    }
    if (result.renderer?.startsWith("none")) {
      this.resultTarget.replaceChildren(h("div.snapshot-test__bar", {}, chooser),
        h("p.notice", { role: "status" }, "Renderer None: the cards get an empty pixel in place of the webcam picture. "
          + "The webcam is not asked, and the commands before and after do not run."))
      return
    }
    const kb = result.bytes >= 1e6 ? `${(result.bytes / 1e6).toFixed(1)} MB` : `${Math.round(result.bytes / 1e3)} kB`
    this.resultTarget.replaceChildren(
      h("div.snapshot-test__bar", {}, chooser,
        h("span.snapshot-test__facts", {}, [webcams.length > 1 ? "" : result.webcam, `${result.width} × ${result.height}`, kb,
          `${result.seconds} s`, result.renderer ? `rendered by ${result.renderer}` : ""].filter(Boolean).join(" · "))),
      h("img.snapshot-test__picture", { src: result.image, alt: `Test picture of ${result.webcam}` }))
  }
}

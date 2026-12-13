import { Controller } from "@hotwired/stimulus"
import { h, icon } from "../lib/dom.js"

const LIMIT = 12

// The search below Return: finds settings, sections, cards, webcams, presets, buttons, servers and people on both
// pages, and goes there (the page switched, its accordions opened, the match lit up for a moment).
export default class extends Controller {
  static targets = ["input", "results"]

  connect() {
    this.active = -1
    this.keys = (event) => {
      const typing = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)
      if ((event.key === "k" && (event.ctrlKey || event.metaKey)) || (event.key === "/" && !typing)) {
        event.preventDefault()
        this.inputTarget.focus()
        this.inputTarget.select()
      }
    }
    window.addEventListener("keydown", this.keys)
  }

  disconnect() {
    window.removeEventListener("keydown", this.keys)
  }

  // The servers page loads when it is first shown: load it now, so its servers and people can be found.
  async prepare() {
    const servers = document.querySelector('[data-controller~="community"]')
    const community = servers && this.application.getControllerForElementAndIdentifier(servers, "community")
    if (!community || community.loaded) return
    await community.show()
    if (this.inputTarget.value.trim() && document.activeElement === this.inputTarget) this.search()  // typed while it loaded
  }

  search() {
    const words = this.inputTarget.value.trim().toLowerCase().split(/\s+/).filter(Boolean)
    const scored = words.length ? this.index().map((item) => ({ item, score: score(item, words) }))
      .filter(({ score }) => score > 0).sort((a, b) => b.score - a.score) : []
    // Things named like the search come first; things only found by where they are (every setting of the
    // "Webcam snapshot" card for "web") only fill up a short list.
    const named = scored.filter(({ item }) => words.every((word) => item.title.toLowerCase().includes(word)))
    this.found = (named.length >= 4 ? named : scored).slice(0, LIMIT).map(({ item }) => item)
    this.active = this.found.length ? 0 : -1
    this.draw(words)
  }

  keydown(event) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (!this.found?.length) return
      event.preventDefault()
      this.active = (this.active + (event.key === "ArrowDown" ? 1 : -1) + this.found.length) % this.found.length
      this.mark()
    } else if (event.key === "Enter") {
      event.preventDefault()
      if (this.found?.[this.active]) this.go(this.found[this.active])
    } else if (event.key === "Escape") {
      this.close(true)
    }
  }

  blur() {
    setTimeout(() => {
      if (!this.element.contains(document.activeElement)) this.close(false)
    }, 120)
  }

  close(clear) {
    if (clear) this.inputTarget.value = ""
    this.resultsTarget.hidden = true
    this.inputTarget.setAttribute("aria-expanded", "false")
  }

  // -- what can be found ------------------------------------------------------------------------------------

  index() {
    const items = []
    for (const [page, root] of [["settings", document.querySelector('[data-view-target="settings"]')],
      ["servers", document.querySelector('[data-view-target="servers"]')]]) {
      if (!root) continue
      const pageName = page === "settings" ? "Settings" : "Servers & users"
      for (const card of root.querySelectorAll("section.card")) {
        const cardTitle = text(card.querySelector(".card__title"))
        items.push({ page, element: card, title: cardTitle, detail: text(card.querySelector(".card__text")), where: pageName, kind: "card" })
        const add = (element, title, detail, kind) => {
          if (!title || hiddenIn(element, root)) return
          const fold = element.closest(".section-fold")
          const foldTitle = fold && fold !== element ? text(fold.querySelector(".section-fold__title .group__subtitle")) : ""
          items.push({ page, element, title, detail, kind, where: [cardTitle, foldTitle].filter(Boolean).join(" › ") })
        }
        for (const fold of card.querySelectorAll(".section-fold")) {
          add(fold, text(fold.querySelector(".group__subtitle")), text(fold.querySelector(".section-fold__title .field__help")), "section")
        }
        for (const divider of card.querySelectorAll(".group__divider, .webcams__head")) {
          add(divider, text(divider.querySelector(".group__subtitle")), text(divider.querySelector(".field__help")), "section")
        }
        for (const field of card.querySelectorAll("[data-field]")) {
          add(field, text(field.querySelector(".field__label")), text(field.querySelector(".field__help")), "setting")
        }
        for (const name of card.querySelectorAll("input.preset__name")) add(name.closest(".preset") || name, name.value, "Preset", "item")
        // Webcams, servers, people and buttons: rows with their name in bold.
        for (const strong of card.querySelectorAll("strong")) {
          const row = strong.closest(".cam, .server, .person, .button-card, .choice, li") || strong.parentElement
          if (row.closest("[data-field]") || row.closest(".notice")) continue
          add(row, text(strong), text(strong.nextElementSibling), "item")
        }
      }
    }
    return items
  }

  // -- the list ---------------------------------------------------------------------------------------------

  draw(words) {
    const query = this.inputTarget.value.trim()
    if (!query) return this.close(false)
    this.resultsTarget.replaceChildren(...(this.found.length ? this.found.map((item, index) =>
      h("button.search__result", { type: "button", role: "option", id: `search-${index}`, tabindex: "-1",
        onmousedown: (event) => event.preventDefault(), onclick: () => this.go(item) },
      icon(KIND_ICONS[item.kind] || "search", "search__icon"),
      h("span.search__text", {}, h("span.search__title", {}, highlight(item.title, words)),
        h("span.search__where", {}, item.where)))) : [h("p.search__empty", {}, `Nothing called “${query}”.`)]))
    this.resultsTarget.hidden = false
    this.inputTarget.setAttribute("aria-expanded", "true")
    this.mark()
  }

  mark() {
    ;[...this.resultsTarget.querySelectorAll(".search__result")].forEach((row, index) => {
      row.classList.toggle("is-active", index === this.active)
      row.setAttribute("aria-selected", String(index === this.active))
      if (index === this.active) row.scrollIntoView({ block: "nearest" })
    })
    if (this.active >= 0) this.inputTarget.setAttribute("aria-activedescendant", `search-${this.active}`)
    else this.inputTarget.removeAttribute("aria-activedescendant")
  }

  // -- going there ------------------------------------------------------------------------------------------

  go(item) {
    this.close(true)
    const hash = item.page === "servers" ? "#servers" : "#settings"
    if (location.hash !== hash) location.hash = hash
    // After the view switched pages (hashchange): open the accordions around it, then scroll and light it up.
    setTimeout(() => {
      for (let fold = item.element.parentElement?.closest("details"); fold; fold = fold.parentElement?.closest("details")) fold.open = true
      if (item.element.tagName === "DETAILS") item.element.open = true
      item.element.scrollIntoView({ behavior: "smooth", block: "center" })
      item.element.classList.remove("search-hit")
      void item.element.offsetWidth  // restart the animation when found twice
      item.element.classList.add("search-hit")
      setTimeout(() => item.element.classList.remove("search-hit"), 2000)
      item.element.querySelector("input:not([type=hidden]), select, textarea, button")?.focus({ preventScroll: true })
    }, 60)
  }
}

const KIND_ICONS = { card: "palette", section: "chevron-down", setting: "edit", item: "search" }

const text = (element) => element?.textContent.replace(/\s+/g, " ").trim() || ""

// Hidden by its settings (like the commands with renderer None), not just by the page being in the background.
function hiddenIn(element, root) {
  for (let node = element; node && node !== root; node = node.parentElement) if (node.hidden) return true
  return false
}

function score(item, words) {
  const title = item.title.toLowerCase()
  const rest = `${item.detail} ${item.where}`.toLowerCase()
  let total = 0
  for (const word of words) {
    if (title.startsWith(word)) total += 6
    else if (new RegExp(`\\b${escape(word)}`).test(title)) total += 4
    else if (title.includes(word)) total += 3
    else if (rest.includes(word)) total += 1
    else return 0
  }
  return total + (item.kind === "setting" ? 0.5 : 0)
}

const escape = (word) => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")

function highlight(title, words) {
  const pattern = new RegExp(`(${words.map(escape).join("|")})`, "ig")
  return title.split(pattern).map((part, index) => index % 2 ? h("mark", {}, part) : part)
}

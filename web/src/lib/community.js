import { h, icon } from "./dom.js"

// Servers & users: the API (/server/mooncord/community) and the pieces its page and the setup wizard share.
export const COMMUNITY_URL = "/server/mooncord/community"
export const USER_ID_HELP = "Names are searched among the members of Mooncord's servers; a user ID finds anyone on Discord. To copy one: Discord → Settings → Advanced → Developer Mode on; then right-click them → Copy User ID."
const ID = /^\d{15,21}$/

async function call(url, body) {
  const response = await fetch(url, { method: body ? "POST" : "GET", cache: "no-store",
    headers: { Accept: "application/json", ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined })
  if (response.status === 401 || response.status === 403) throw new Error("Moonraker asked for a login.")
  if (!response.ok) throw new Error(`Moonraker answered ${response.status}.`)
  const json = await response.json()
  return json.result ?? json
}

export const communityRequest = (body) => call(COMMUNITY_URL, body)
export const searchUsers = (query) => call(`${COMMUNITY_URL}?search=${encodeURIComponent(query)}`)

function avatar(item, colour) {
  return item.avatar ? h("img.person__avatar", { src: item.avatar, alt: "", width: 32, height: 32, loading: "lazy" })
    : h("span.person__avatar", colour ? { style: `background:${colour}` } : {}, (item.name || "#").slice(0, 1).toUpperCase())
}

// A user (or role) as a row: avatar, name, @username (or the ID), and a remove button when onRemove is given.
export function person(item, onRemove, colour) {
  const name = item.name || (item.missing ? "No such Discord user" : "Unknown")
  return h(item.missing ? "div.person.person--missing" : "div.person", { title: item.id },
    avatar(item, colour),
    h("span.person__text", {}, h("strong", {}, name),
      item.username ? h("span", {}, `@${item.username}`) : h("span.mono", {}, item.id)),
    onRemove ? h("button.icon-button.icon-button--danger", { type: "button", title: "Remove",
      "aria-label": `Remove ${item.name || item.id}`, onclick: () => onRemove(item) }, icon("trash")) : null)
}

// A field to find a user by name (among the members of Mooncord's servers) or by user ID, with suggestions
// as you type: the arrow keys choose, Enter adds. `has(id)` says who is in the list already.
export function userPicker({ placeholder = "Name or user ID", has = () => false, onAdd }) {
  let results = []
  let active = 0
  let asked = 0
  let timer = null
  const input = h("input", { type: "text", placeholder, "aria-label": placeholder, autocomplete: "off", spellcheck: "false",
    role: "combobox", "aria-autocomplete": "list", "aria-expanded": "false" })
  const list = h("div.user-menu", { role: "listbox", hidden: true })
  const status = h("p.picker__status", { hidden: true })
  const add = h("button.button.button--tonal", { type: "button", disabled: true }, icon("plus"), "Add")

  const say = (text, tone = "") => {
    status.hidden = !text
    status.textContent = text || ""
    status.dataset.tone = tone
  }
  const choose = (item) => {
    if (!item || has(item.id)) return
    onAdd(item.id)
  }
  const show = () => {
    const open = results.length > 0
    list.hidden = !open
    input.setAttribute("aria-expanded", String(open))
    add.disabled = !results.some((item) => !has(item.id))
    list.replaceChildren(...results.map((item, index) => {
      const added = has(item.id)
      const row = h(index === active ? "div.user-option.is-active" : "div.user-option", {
        role: "option", "aria-selected": String(index === active), "aria-disabled": String(added),
        onmousedown: (event) => event.preventDefault(),  // keep the focus in the field
        onclick: () => choose(item), onmouseenter: () => { active = index; mark() } },
        avatar(item),
        h("span.user-option__text", {}, h("strong", {}, item.name || item.id),
          h("span", {}, [item.username ? `@${item.username}` : item.id, item.servers?.length ? ` · ${item.servers.join(", ")}` : ""].join(""))),
        added ? h("span.user-option__added", {}, icon("check"), "Added") : null)
      return row
    }))
  }
  const mark = () => [...list.children].forEach((row, index) => {
    row.classList.toggle("is-active", index === active)
    row.setAttribute("aria-selected", String(index === active))
  })
  const lookup = async () => {
    const query = input.value.trim().replace(/^@/, "")
    const id = ID.test(query)
    if (query.length < 2) {
      results = []
      say("")
      return show()
    }
    const mine = ++asked
    say(id ? "Checking the ID…" : "Searching…")
    let answer
    try {
      answer = await searchUsers(query)
    } catch (error) {
      answer = { results: [], error: error.message }
    }
    if (mine !== asked) return  // a newer search is on its way
    results = answer.results || []
    if (answer.offline) {
      results = id ? [{ id: query, name: "", username: "" }] : []
      say(id ? "Mooncord is not running, so the ID can't be checked: it is added as typed."
        : "Mooncord is not running: names can't be searched. Use the user ID.", "warning")
    } else if (answer.error) {
      say(answer.error, "error")
    } else if (!results.length) {
      say(`No member of Mooncord's servers has a name starting with “${query}”. Discord lets bots search names only on their own servers: for anyone else, paste their user ID.`, "warning")
    } else {
      say("")
    }
    active = Math.max(0, results.findIndex((item) => !has(item.id)))
    show()
  }

  input.addEventListener("input", () => {
    clearTimeout(timer)
    timer = setTimeout(lookup, ID.test(input.value.trim()) ? 0 : 250)
  })
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (!results.length) return
      event.preventDefault()
      active = (active + (event.key === "ArrowDown" ? 1 : results.length - 1)) % results.length
      mark()
    } else if (event.key === "Enter") {
      event.preventDefault()
      choose(results[active])
    } else if (event.key === "Escape" && results.length) {
      event.preventDefault()
      results = []
      show()
    }
  })
  input.addEventListener("blur", () => setTimeout(() => {
    list.hidden = true
    input.setAttribute("aria-expanded", "false")
  }, 100))
  input.addEventListener("focus", () => {
    if (results.length) show()
  })
  add.addEventListener("click", () => choose(results[active]?.id && !has(results[active].id) ? results[active] : results.find((item) => !has(item.id))))

  const element = h("div.picker", {},
    h("div.picker__row", {}, h("div.picker__field", {}, h("div.input", {}, icon("search"), input), list), add), status)
  element.focus = () => input.focus()
  return element
}

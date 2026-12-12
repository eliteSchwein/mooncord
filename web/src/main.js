import { Application } from "@hotwired/stimulus"
import InviteController from "./controllers/invite_controller.js"
import NavController from "./controllers/nav_controller.js"
import RestartController from "./controllers/restart_controller.js"
import SettingsController from "./controllers/settings_controller.js"
import ButtonsController from "./controllers/buttons_controller.js"
import AccessController from "./controllers/access_controller.js"
import SetupController from "./controllers/setup_controller.js"

const application = Application.start()
application.register("invite", InviteController)
application.register("nav", NavController)
application.register("restart", RestartController)
application.register("settings", SettingsController)
application.register("buttons", ButtonsController)
application.register("access", AccessController)
application.register("setup", SetupController)

// The favicon is the logo on the page: inlined once, not twice.
const logo = document.querySelector(".topbar__logo img")
const icon = document.querySelector("link[rel=icon]")
if (logo && icon) icon.href = logo.src

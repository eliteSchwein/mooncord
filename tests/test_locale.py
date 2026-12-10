from mooncord.locale import Locale, format_time, render


def test_render_paths_and_functions():
    context = {"state": {"print_stats": {"filename": "cube.gcode"}}, "function": {"current_percent": 0.456},
               "time": {"left": 3725}, "history": {"used": 12345.0}}
    assert render("${state.print_stats.filename}", context) == "cube.gcode"
    assert render("${percent:0:function.current_percent}%", context) == "46%"
    assert render("${percent:1:function.current_percent}", context) == "45.6"
    assert render("${formatTime:time.left}", context) == "1h 2m 5s"
    assert render("${reduce:1000:2:history.used}m", context) == "12.35m"
    assert render("${substr:4:state.print_stats.filename}", context) == "cube"
    assert render("${missing.value}", context) == "N/A"
    assert render("${timestamp:time.missing}", context) == "N/A"


def test_format_time_negative_and_short():
    assert format_time(59) == "0m 59s"
    assert format_time(-61) == "-1m 1s"
    assert format_time(float("nan")) == "0m 0s"


def test_locale_falls_back_to_english_and_nests_templates():
    locale = Locale({"language": {"messages": "de"}})
    assert locale.text("embeds.printjob_start.title")
    assert "Bob" in locale.text("messages.answers.upload_successful", filename="a.gcode", username="Bob")
    assert Locale({"language": {"messages": "../etc"}}).text("embeds.ready.title") == "Printer Ready"


def test_conditional_and_icon_functions():
    from mooncord.locale import render

    context = {
        "timelapse_settings": {"enabled": True},
        "server_info": {"components": ["history", "timelapse"]},
        "data": {"status": "completed"},
        "config": {"icon completed": {"icon": "🟢"}},
    }
    assert render("${isMatching:timelapse_settings.enabled:true:'PRIMARY':'SECONDARY'}", context) == "PRIMARY"
    assert render("${isMatching:timelapse_settings.enabled:true:false:true}", context) == "false"
    assert render("Timelapse ${isMatching:timelapse_settings.enabled:true:active:inactive}", context) == "Timelapse active"
    assert render("${isPresent:server_info.components:'timelapse':true:false}", context) == "true"
    assert render("${isPresent:server_info.components:'spoolman':true:false}", context) == "false"
    assert render("${icon:data.status}", context) == "🟢"
    assert render("${blank:formatTime:time.left}", context) == "${formatTime:time.left}"

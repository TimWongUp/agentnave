//! Preset rule sections, switches, templates and assembly order loaded from the shared
//! `src/agentnave/orchestration_rules.json` packaged with the Python service.
use super::language;
use serde_json::{Value, json};
use std::sync::LazyLock;

struct Catalogs {
    zh: Value,
    en: Value,
}

/// The file's own texts are Chinese, which the service package and `agn-setup` read by the same
/// keys; its `en` block holds the English text of each of those keys and is laid over them.
static CATALOGS: LazyLock<Catalogs> = LazyLock::new(|| {
    let mut zh: Value = serde_json::from_str(include_str!(
        "../../../../src/agentnave/orchestration_rules.json"
    ))
    .expect("valid bundled orchestration rules");
    let english = zh
        .as_object_mut()
        .and_then(|fields| fields.remove("en"))
        .expect("en block in orchestration_rules.json");
    let mut en = zh.clone();
    overlay(&mut en, english);
    Catalogs { zh, en }
});

/// Objects are merged key by key; anything else is replaced.
fn overlay(base: &mut Value, over: Value) {
    match (base, over) {
        (Value::Object(base), Value::Object(over)) => {
            for (key, value) in over {
                overlay(base.entry(key).or_insert(Value::Null), value);
            }
        }
        (base, over) => *base = over,
    }
}

/// The Chinese catalog, whose sentences the legacy migrations in `roles` rewrite to.
pub(super) fn catalog() -> &'static Value {
    &CATALOGS.zh
}

pub(super) fn catalog_in(lang: &str) -> &'static Value {
    if lang == "en" {
        &CATALOGS.en
    } else {
        &CATALOGS.zh
    }
}

fn str_at(node: &'static Value, key: &str) -> &'static str {
    node[key]
        .as_str()
        .unwrap_or_else(|| panic!("missing string {key} in orchestration_rules.json"))
}

/// Whether the rules view holds an image card (`image_generation`: the image seats, see
/// `seats::rules_view`); however many there are, the rules carry one image line.
pub(super) fn has_image(document: &Value) -> bool {
    document["image_generation"]
        .as_array()
        .is_some_and(|seats| !seats.is_empty())
}

/// A section of the Chinese catalog.
pub(super) fn section(name: &str) -> &'static str {
    section_in("zh", name)
}

pub(super) fn section_in(lang: &str, name: &str) -> &'static str {
    str_at(&catalog_in(lang)["sections"], name)
}

/// Whether `line` is one whole line of the catalog's texts, a meeting count filled in.
pub(super) fn is_generated_line(line: &str) -> bool {
    fn any_text(node: &Value, matches: &dyn Fn(&str) -> bool) -> bool {
        match node {
            Value::String(text) => text.lines().any(matches),
            Value::Array(items) => items.iter().any(|item| any_text(item, matches)),
            Value::Object(fields) => fields.values().any(|item| any_text(item, matches)),
            _ => false,
        }
    }
    any_text(catalog(), &|known| {
        known == line
            || known.split_once("{count}").is_some_and(|(before, after)| {
                line.strip_prefix(before)
                    .and_then(|rest| rest.strip_suffix(after))
                    .is_some_and(|count| count.parse::<u8>().is_ok())
            })
    })
}

fn flag(document: &Value, path: &str, default: bool) -> bool {
    path.split('.')
        .try_fold(document, |current, key| current.get(key))
        .and_then(Value::as_bool)
        .unwrap_or(default)
}

fn switched_section(document: &Value, switch_name: &str) -> &'static str {
    let lang = language::of(document);
    let switch = &catalog_in(lang)["switches"][switch_name];
    let default = switch["default"]
        .as_bool()
        .expect("switch default in orchestration_rules.json");
    let branch = if flag(document, str_at(switch, "field"), default) {
        "when_true"
    } else {
        "when_false"
    };
    section_in(lang, str_at(switch, branch))
}

fn choice_known(choice: &Value, md: &'static Value) -> bool {
    choice
        .get("provider")
        .and_then(Value::as_str)
        .is_some_and(|provider| md["provider_names"][provider].is_string())
}

fn seat_configured(seat: &Value, md: &'static Value) -> bool {
    let Some(fields) = seat.as_object() else {
        return false;
    };
    let fallbacks = fields
        .get("fallbacks")
        .and_then(Value::as_array)
        .map(Vec::as_slice)
        .unwrap_or(&[]);
    choice_known(seat, md) || fallbacks.iter().any(|choice| choice_known(choice, md))
}

pub(super) fn meeting_line(document: &Value) -> Option<String> {
    let md = &catalog_in(language::of(document))["meeting_defaults"];
    let meeting = document.get("meeting")?.as_object()?;
    let count = meeting.get("count")?.as_u64()?;
    let configured = meeting
        .get("seats")
        .and_then(Value::as_array)
        .map(|list| {
            list.iter()
                .take(count as usize)
                .filter(|seat| seat_configured(seat, md))
                .count()
        })
        .unwrap_or(0);
    let key = match configured {
        0 => "none_named",
        len if len == count as usize => "all_named",
        _ => "some_named",
    };
    Some(str_at(md, key).replace("{count}", &count.to_string()))
}

/// The switches that swap one line of a shared section instead of choosing a whole section:
/// `lead_only` and `boss_core` are mutually exclusive. `score` follows the extension.
const LINE_SWITCHES: [&str; 3] = ["lead_only", "boss_core", "score"];

/// Whether the line of `switch` is swapped in the section `name`.
fn replaces_in(switch: &'static Value, name: &str) -> bool {
    switch["replaces_in"]
        .as_array()
        .expect("line switch replaces_in in orchestration_rules.json")
        .iter()
        .any(|section| section.as_str() == Some(name))
}

fn assemble_steps(
    document: &Value,
    steps: &[Value],
    apply_line_switches: bool,
    with_t3_sections: bool,
) -> String {
    let lang = language::of(document);
    let rules = catalog_in(lang);
    let line_switches: Vec<&'static Value> = LINE_SWITCHES
        .iter()
        .map(|name| &rules["switches"][*name])
        .filter(|switch| {
            let default = switch["default"]
                .as_bool()
                .expect("line switch default in orchestration_rules.json");
            (apply_line_switches || str_at(switch, "field") == "extensions.score")
                && flag(document, str_at(switch, "field"), default)
        })
        .collect();
    let mut out = String::new();
    for step in steps {
        let name = step
            .as_str()
            .expect("order step string in orchestration_rules.json");
        match name {
            "meeting_defaults" => {
                if let Some(line) = meeting_line(document) {
                    out.push_str(&line);
                }
            }
            "enabled_roles" => out.push_str(&super::roles::enabled_lines(document)),
            "image_generation" => {
                if has_image(document) {
                    out.push_str(section_in(lang, "image_generation"));
                }
            }
            "dispatch_split" | "dispatch_decision" => {
                if with_t3_sections {
                    out.push_str(section_in(lang, "t3_non_t3_heading"));
                }
                out.push_str(section_in(lang, name));
            }
            name if rules["switches"].get(name).is_some() => {
                out.push_str(switched_section(document, name));
            }
            _ => {
                let mut text = section_in(lang, name).to_owned();
                for switch in line_switches
                    .iter()
                    .filter(|switch| replaces_in(switch, name))
                {
                    text = text.replace(str_at(switch, "when_false"), str_at(switch, "when_true"));
                }
                out.push_str(&text);
            }
        }
    }
    out
}

/// Who picks the seats (ADR-0155): `decision` hands `seat="auto"` to the decision model, anything
/// else is the boss picking by name.
pub(super) fn picker(document: &Value) -> &'static str {
    if document["picker"] == "decision" {
        "decision"
    } else {
        "boss"
    }
}

/// The assembly a mode's text follows: the split body ends in the sentence of whoever picks the
/// seats, kept under `order.decision` for the decision model.
fn order_key<'a>(document: &Value, mode: &'a str) -> &'a str {
    if mode == "split" && picker(document) == "decision" {
        "decision"
    } else {
        mode
    }
}

/// The T3 sections of a mode by whoever picks the seats; None for a mode without them.
pub(super) fn t3_key(document: &Value, mode: &str) -> Option<&'static str> {
    let decision = picker(document) == "decision";
    match mode {
        "split" | "custom" if decision => Some("decision"),
        "split" => Some("split"),
        "custom" => Some("custom"),
        _ => None,
    }
}

pub(super) fn preset_text(document: &Value, mode: &str) -> Option<String> {
    let steps = catalog()["order"]
        .get(order_key(document, mode))?
        .as_array()?;
    Some(assemble_steps(document, steps, true, false))
}

/// A preset's text with its dispatch split into "outside T3 Code" and the T3 sections in `suffix`.
pub(super) fn preset_text_for_t3(document: &Value, mode: &str, suffix: &str) -> Option<String> {
    let steps = catalog()["order"]
        .get(order_key(document, mode))?
        .as_array()?;
    let mut text = assemble_steps(document, steps, true, true);
    text.push_str(suffix);
    Some(text)
}

/// The T3 sections a file gets in `mode` when a selected CLI reads it; None for the modes without a
/// T3 mode or a file no selected CLI reads.
pub(super) fn t3_additions(document: &Value, mode: &str, selected_reader: bool) -> Option<String> {
    selected_reader
        .then(|| t3_suffix_in(language::of(document), t3_key(document, mode)?))
        .flatten()
}

/// The sentence a custom text gets for whoever picks the seats: our generated dispatch and T3
/// sentences of the other picker are swapped for this one's; anything else stays as written.
fn first_line(lang: &str, name: &str) -> &'static str {
    section_in(lang, name)
        .trim_start_matches('\n')
        .lines()
        .next()
        .unwrap_or_else(|| panic!("{name} line"))
}

/// The sentences that differ by picker, boss's and the decision model's in pairs: the dispatch
/// sentence, then the T3 one.
fn picker_pairs(lang: &str) -> [(&'static str, &'static str); 2] {
    [
        (
            first_line(lang, "dispatch_split"),
            first_line(lang, "dispatch_decision"),
        ),
        (
            first_line(lang, "t3_pick_boss"),
            first_line(lang, "t3_pick_decision"),
        ),
    ]
}

fn named_picker_pairs(lang: &str) -> [(&'static str, &'static str); 2] {
    [
        (
            section_in(lang, "dispatch_split_named"),
            section_in(lang, "dispatch_decision_named"),
        ),
        (
            section_in(lang, "t3_pick_boss_named"),
            section_in(lang, "t3_pick_decision_named"),
        ),
    ]
}

/// Only replace generated lines, including ones copied into custom rules; those are kept in the
/// language they were copied in, whatever the rules language is now.
pub(super) fn apply_specialists(document: &Value, mut text: String) -> String {
    let extension = flag(document, "extensions.specialists", true);
    let enabled = extension
        && document["auto_specialists"] != false
        && document["has_configured_bots"] != false;
    text = restore_specialists(&text);
    let decision = picker(document) == "decision";
    for lang in language::ALL {
        for (active, named) in picker_pairs(lang).into_iter().zip(named_picker_pairs(lang)) {
            let (boss, model) = if enabled { active } else { named };
            let replacement = if decision { model } else { boss };
            for line in [active.0, active.1, named.0, named.1] {
                if line != replacement {
                    text = text.replace(line, replacement);
                }
            }
        }
    }
    if !extension {
        for (on, off) in all_specialist_clauses() {
            text = text.replace(on, off);
        }
    }
    text
}

/// What the rules say of specialists beyond the picker lines, and the same without them, which is
/// written while the extension is off (ADR-0181). The picker lines are the `_named` ones then.
fn specialist_clauses(lang: &str) -> impl Iterator<Item = (&'static str, &'static str)> + use<> {
    catalog_in(lang)["specialists_off"]
        .as_array()
        .expect("specialists_off in orchestration_rules.json")
        .iter()
        .map(|clause| (str_at(clause, "on"), str_at(clause, "off")))
}

fn all_specialist_clauses() -> impl Iterator<Item = (&'static str, &'static str)> {
    language::ALL.into_iter().flat_map(specialist_clauses)
}

/// Custom rules copied while the extension was off, back in the wording everything here knows.
pub(super) fn restore_specialists(text: &str) -> String {
    all_specialist_clauses().fold(text.to_owned(), |text, (on, off)| text.replace(off, on))
}

/// The same pairs for the page, which swaps them in the custom text as it is typed.
fn picker_lines(pairs: [(&str, &str); 2]) -> Value {
    json!({"boss": pairs.map(|(boss, _)| boss), "decision": pairs.map(|(_, decision)| decision)})
}

pub(super) fn swap_picker(text: &str, picker: &str) -> String {
    let mut text = text.to_owned();
    let pairs = language::ALL.into_iter().flat_map(|lang| {
        picker_pairs(lang)
            .into_iter()
            .chain(named_picker_pairs(lang))
    });
    for (boss, decision) in pairs {
        let (old, new) = if picker == "decision" {
            (boss, decision)
        } else {
            (decision, boss)
        };
        text = text.replace(old, new);
    }
    text
}

/// Active and named-specialist variants of the T3 suffix for a preset mode, so copied custom
/// rules do not get a second T3 section appended when auto-specialists is off or no bots exist.
pub(super) fn t3_suffix_variants(mode: &str) -> Vec<String> {
    language::ALL
        .into_iter()
        .flat_map(|lang| t3_suffix_variants_in(lang, mode))
        .collect()
}

fn t3_suffix_variants_in(lang: &str, mode: &str) -> Vec<String> {
    let Some(active) = t3_suffix_in(lang, mode) else {
        return Vec::new();
    };
    let mut variants = vec![active.clone()];
    let mut named = active;
    for (act, nam) in picker_pairs(lang).into_iter().zip(named_picker_pairs(lang)) {
        named = named.replace(act.0, nam.0).replace(act.1, nam.1);
    }
    if named != variants[0] {
        variants.push(named);
    }
    variants
}

/// The provider names of the CLIs T3 orchestration is on for, in `T3_BOSSES` order.
fn t3_reader_names(lang: &str, readers: &[&str]) -> String {
    let md = &catalog_in(lang)["meeting_defaults"];
    let names: Vec<&str> = super::T3_BOSSES
        .iter()
        .filter(|id| readers.contains(id))
        .filter_map(|id| md["provider_names"][*id].as_str())
        .collect();
    names.join(str_at(md, "separator"))
}

/// The block of a boss that is on in T3 Code but off outside it: the shared rules limited to the
/// selected `readers` in T3 Code, then the T3 sections.
pub(super) fn t3_only_text(document: &Value, readers: &[&str]) -> String {
    let dispatch = if picker(document) == "decision" {
        "dispatch_decision"
    } else {
        "dispatch"
    };
    let lang = language::of(document);
    let only = &catalog_in(lang)["t3_only"];
    let steps_of = |key: &str| -> Vec<Value> {
        only[key]
            .as_array()
            .unwrap_or_else(|| panic!("t3_only.{key} in orchestration_rules.json"))
            .clone()
    };
    // The scope sentence names the readers it authorizes, filled in apart from the user's own text.
    let (scope, base): (Vec<Value>, Vec<Value>) = steps_of("base")
        .into_iter()
        .partition(|step| step.as_str() == Some("t3_only_scope"));
    let mut text = assemble_steps(document, &base, true, false);
    for step in scope {
        text.push_str(
            &section_in(lang, step.as_str().expect("t3_only step string"))
                .replace("{names}", &t3_reader_names(lang, readers)),
        );
    }
    for step in steps_of(dispatch) {
        text.push_str(section_in(
            lang,
            step.as_str().expect("t3_only step string"),
        ));
    }
    text
}

#[cfg(test)]
pub(super) fn t3_suffix(mode: &str) -> Option<String> {
    t3_suffix_in("zh", mode)
}

pub(super) fn t3_suffix_in(lang: &str, mode: &str) -> Option<String> {
    let steps = catalog_in(lang)["t3_order"].get(mode)?.as_array()?;
    let mut out = String::new();
    for step in steps {
        let name = step
            .as_str()
            .expect("t3_order step string in orchestration_rules.json");
        out.push_str(section_in(lang, name));
    }
    (!out.is_empty()).then_some(out)
}

fn split_role_base(document: &Value) -> String {
    let steps = catalog()["order"]["split"]
        .as_array()
        .expect("split order in orchestration_rules.json");
    let end = steps
        .iter()
        .position(|step| step.as_str() == Some("enabled_roles"))
        .unwrap_or(steps.len());
    assemble_steps(document, &steps[..end], false, false)
}

pub(super) fn score_clause(document: &Value, text: &str) -> String {
    language::ALL
        .into_iter()
        .fold(text.to_owned(), |text, lang| {
            let switch = &catalog_in(lang)["switches"]["score"];
            let off = str_at(switch, "when_false");
            let on = str_at(switch, "when_true");
            if flag(document, str_at(switch, "field"), false) {
                text.replace(off, on)
            } else {
                text.replace(on, off)
            }
        })
}

/// What the page needs of the language the rules are not in: custom text copied before a switch
/// keeps its generated lines, which still follow the seats and the picker.
fn other_language(lang: &str) -> Value {
    let other = if lang == "en" { "zh" } else { "en" };
    json!({
        "picker_lines": picker_lines(picker_pairs(other)),
        "named_picker_lines": picker_lines(named_picker_pairs(other)),
        "specialists_off": catalog_in(other)["specialists_off"],
        "image_generation": section_in(other, "image_generation"),
        "role_sections": super::roles::sections_in(other, false),
        "role_sections_medium": super::roles::sections_in(other, true),
    })
}

fn dispatch_parts(document: &Value, tail: &str) -> Value {
    let section = |name: &str| section_in(language::of(document), name);
    json!({
        "base": score_clause(document, section("shared")),
        "parallel_writes_asked": section("parallel_writes_when_asked"),
        "parallel_writes_own": section("parallel_writes_by_boss"),
        "checks": section("shared_checks"),
        "meetings_asked": section("meetings_when_asked"),
        "meetings_own": section("meetings_on_tradeoffs"),
        "tail": section(tail),
    })
}

pub(super) fn presets_payload(document: &Value) -> Value {
    let lang = language::of(document);
    let section = |name: &str| section_in(lang, name);
    let rules = catalog_in(lang);
    let md = &rules["meeting_defaults"];
    let lead = &rules["switches"]["lead_only"];
    let core = &rules["switches"]["boss_core"];
    let default_count = md["default_count"]
        .as_u64()
        .expect("meeting default_count in orchestration_rules.json");
    let t3: serde_json::Map<String, Value> = rules["t3_order"]
        .as_object()
        .expect("t3_order object in orchestration_rules.json")
        .keys()
        .filter_map(|mode| Some((mode.clone(), json!(t3_suffix_in(lang, mode)?))))
        .collect();
    json!({"meetings": super::text_of(document, "meetings"),
        "split": super::text_of(document, "split").map(|text| apply_specialists(document, text)),
        "picker": picker(document),
        "language": lang,
        "other_language": other_language(lang),
        "picker_lines": picker_lines(picker_pairs(lang)),
        "named_picker_lines": picker_lines(named_picker_pairs(lang)),
        "has_configured_bots": document["has_configured_bots"],
        "specialists": flag(document, "extensions.specialists", true),
        "specialists_off": rules["specialists_off"],
        "meeting": meeting_line(document),
        "meetings_parts": {"head": section("meetings_only_head"), "tail": section("meetings_only_tail"), "meetings_asked": section("meetings_when_asked"), "meetings_own": section("meetings_on_tradeoffs")},
        "meeting_parts": {"default_count": default_count, "separator": str_at(md, "separator"),
            "all": str_at(md, "all_named"), "some": str_at(md, "some_named"), "none": str_at(md, "none_named")},
        "image_generation": section("image_generation"),
        "role_sections": super::roles::sections_in(lang, false),
        "role_sections_medium": super::roles::sections_in(lang, true),
        "role_base": {"split": split_role_base(document)},
        "decision_parts": dispatch_parts(document, "dispatch_decision"),
        "split_parts": dispatch_parts(document, "dispatch_split"),
        "t3": Value::Object(t3),
        "non_t3_heading": section("t3_non_t3_heading"),
        "lead": {"asked": str_at(lead, "when_false"), "always": str_at(lead, "when_true")},
        "core": {"asked": str_at(core, "when_false"), "always": str_at(core, "when_true")}})
}

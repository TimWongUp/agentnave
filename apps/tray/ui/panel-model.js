"use strict";
// What the menu bar panel shows, worked out of the stage's answer without touching the page (ADR-0182): which offices
// stand open, who is there and what each is about. Whoever is already shown keeps their place while the panel is open.
{
  const { at, activities, shownName } = AN;
  const LINGER = 5 * 60e3; // who has just finished stays this long, so nothing jumps the moment work ends
  const ROW = 3; // people in a row; the latest ones to rest fill it up
  const PLACES = 6; // two rows are an office's share of the panel; the rest wait behind the last place

  const working = (d) => activities(d).some((a) => a.status === "running");
  const meeting = (r) => r.status === "running";
  const recent = (iso, now) => now - at(iso) < LINGER;
  const latest = (list, time) => [...list].sort((a, b) => at(time(b)) - at(time(a)));

  // `next` in the places `before` left them: who stays, stays; who is new takes a place given up, or goes last.
  function keepPlaces(before, next) {
    const wanted = new Set(next), fresh = next.filter((id) => !before.includes(id));
    return [...before.map((id) => (wanted.has(id) ? id : fresh.shift())), ...fresh].filter((id) => id !== undefined);
  }

  // The people at desks of their own: everyone at work or just done, and the latest others while a row has room.
  function peopleOf(m, now, before, alone) {
    const desks = new Map((m.desks || []).filter((d) => d.kind !== "seat").map((d) => [d.key, d]));
    const all = latest(desks.values(), (d) => d.last_prompted || d.last_active);
    const core = all.filter((d) => working(d) || recent(d.last_active, now)).map((d) => d.key);
    const rest = all.map((d) => d.key).filter((key) => !core.includes(key));
    const fill = core.length || alone ? [...rest.filter((key) => before.includes(key)), ...rest.filter((key) => !before.includes(key))] : [];
    return keepPlaces(before, [...core, ...fill.slice(0, Math.max(0, ROW - core.length))]).map((key) => desks.get(key));
  }

  // The meetings that are on or just over; an office at rest shows its last one if that is what it did last.
  function meetingsOf(m, now, people, alone) {
    const desks = new Map([...(m.desks || []), ...(m.optimized?.desks || [])].map((d) => [d.key, d]));
    const rooms = m.rooms || [];
    let shown = rooms.filter((r) => meeting(r) || recent(r.last_active, now));
    const [last] = latest(rooms, (r) => r.last_active);
    if (!shown.length && alone && last && people.every((d) => at(d.last_active) <= at(last.last_active))) shown = [last];
    return shown.map((room) => ({ room, on: meeting(room), seats: (room.seats || []).map((s) => desks.get(s.desk)).filter(Boolean) }));
  }

  // What the people there work on, else what the last of them did. A line that only repeats the office's name is left out.
  function linesOf(m, now, people) {
    const at_ = people.filter(working), done = people.filter((d) => recent(d.last_active, now));
    const of = at_.length ? at_ : done.length ? done : latest(people, (d) => d.last_active).slice(0, 1);
    const jobs = [...new Set(of.map((d) => d.task?.title).filter(Boolean))].filter((job) => job !== shownName(m));
    return jobs.length > 2 ? { first: jobs[0], more: jobs.length - 1 } : { first: jobs[0] || "", second: jobs[1] || "", more: 0 };
  }

  // Since when the office has been at it: its longest running task or round.
  function sinceOf(people, meetings) {
    const starts = [...people.filter(working), ...meetings.filter((one) => one.on).flatMap((one) => one.seats.filter(working))]
      .map((d) => at(d.last_prompted)).filter(Boolean);
    return starts.length ? Math.min(...starts) : 0;
  }

  const busy = (m) => (m.desks || []).some(working) || (m.rooms || []).some(meeting);
  const justDone = (m, now) => (m.desks || []).some((d) => d.kind !== "seat" && recent(d.last_active, now)) || (m.rooms || []).some((r) => recent(r.last_active, now));

  // `before` is the last view while the panel stays open, or null when it opens: { offices, quiet }.
  function view(data, before, now = Date.now()) {
    const managers = new Map((data.managers || []).map((m) => [m.group, m]));
    const ids = [...managers.keys()], get = (id) => managers.get(id);
    let open = ids.filter((id) => busy(get(id)) || justDone(get(id), now));
    // Nobody at work anywhere: the office that worked last stands open, as it was left.
    const alone = !open.length;
    if (alone) open = latest(managers.values(), (m) => m.updated).slice(0, 1).map((m) => m.group);
    const was = (before?.offices || []).map((o) => o.id);
    const order = [...was.filter((id) => open.includes(id)), ...open.filter((id) => !was.includes(id))];
    const offices = order.map((id) => {
      const m = get(id), old = before?.offices.find((o) => o.id === id);
      const people = peopleOf(m, now, old?.people.map((d) => d.key) || [], alone);
      const meetings = meetingsOf(m, now, people, alone);
      return { id, m, busy: busy(m), people, meetings, lines: linesOf(m, now, people), since: sinceOf(people, meetings) };
    });
    const quiet = keepPlaces((before?.quiet || []).map((m) => m.group), ids.filter((id) => !order.includes(id))).map(get);
    return { offices, quiet };
  }

  // Which of an office's people have a place, and how many wait behind the last one.
  const placed = (people, all) => people.length <= PLACES || all ? { shown: people, behind: people.length > PLACES ? [] : null }
    : { shown: people.slice(0, PLACES - 1), behind: people.slice(PLACES - 1) };

  AN.panelModel = { view, placed, working, keepPlaces, LINGER };
}

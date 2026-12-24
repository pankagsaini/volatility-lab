// NSE equity derivatives calendar. The collector refreshes the current year's holidays from Upstox.
const TradingSessions = (() => {
  const holidays = new Set([
    // Historical NSE closures, including shifted holidays and the 2024 election closures.
    "2022-01-26", "2022-03-01", "2022-03-18", "2022-04-14", "2022-04-15", "2022-05-03",
    "2022-08-09", "2022-08-15", "2022-08-31", "2022-10-05", "2022-10-24", "2022-10-26", "2022-11-08",
    "2023-01-26", "2023-03-07", "2023-03-30", "2023-04-04", "2023-04-07", "2023-04-14", "2023-05-01",
    "2023-06-29", "2023-08-15", "2023-09-19", "2023-10-02", "2023-10-24", "2023-11-14", "2023-11-27", "2023-12-25",
    "2024-01-22", "2024-01-26", "2024-03-08", "2024-03-25", "2024-03-29", "2024-04-11", "2024-04-17",
    "2024-05-01", "2024-05-20", "2024-06-17", "2024-07-17", "2024-08-15", "2024-10-02", "2024-11-01",
    "2024-11-15", "2024-11-20", "2024-12-25",
    "2025-02-26", "2025-03-14", "2025-03-31", "2025-04-10", "2025-04-14", "2025-04-18", "2025-05-01",
    "2025-08-15", "2025-08-27", "2025-10-02", "2025-10-21", "2025-10-22", "2025-11-05", "2025-12-25",
    "2026-01-15", "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31", "2026-04-03", "2026-04-14",
    "2026-05-01", "2026-05-28", "2026-06-26", "2026-09-14", "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24", "2026-12-25"
  ]);
  const special = new Map([
    // NSE/FAOP/59126 and 64630.
    ['2023-11-12', {startMins:1095, endMins:1155, label:'MUHURAT'}],
    ['2024-11-01', {startMins:1080, endMins:1140, label:'MUHURAT'}],
    // NSE/MSD/60677 and 61893. Preserve the mid-session break in historical clocks.
    ['2024-03-02', {startMins:555, endMins:750, breakStart:600, breakEnd:690, label:'SPECIAL SESSION'}],
    ['2024-05-18', {startMins:555, endMins:750, breakStart:600, breakEnd:690, label:'SPECIAL SESSION'}],
    ['2024-01-20', {startMins:555, endMins:930, label:'SPECIAL SESSION'}],
    ['2025-02-01', {startMins:555, endMins:930, label:'BUDGET'}],
    ['2026-02-01', {startMins:555, endMins:930, label:'BUDGET'}],
    ['2026-11-08', {startMins:860, endMins:940, label:'MUHURAT'}],
    ['2025-10-21', {startMins:825, endMins:885, label:'MUHURAT'}]
  ]);
  const annual = {"2027":{"closed":["2027-01-26","2027-03-10","2027-03-22","2027-03-26","2027-04-14","2027-04-15","2027-04-19","2027-05-17","2027-06-16","2027-10-29"],"muhurat":"2027-10-29"}}; // verified annual schedules
  const dated = {}; // dated NFO timings
  for (const record of Object.values(annual)) {
    record.closed.forEach(day => holidays.add(day));
    holidays.add(record.muhurat); // The session clock requires separately confirmed hours.
  }
  const lastSourcedYear = 2026 + Object.keys(annual).length;
  function annualSourced(day) {
    if (typeof day !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return false;
    const year = Number(day.slice(0, 4)), parsed = new Date(day + 'T00:00:00Z');
    return year >= 2022 && year <= lastSourcedYear && Number.isFinite(parsed.getTime())
      && parsed.toISOString().slice(0, 10) === day;
  }
  function regularClose(day) {
    return day < '2026-08-03' ? 930 : day < '2026-12-07' ? 940 : 945;
  }
  function sourced(day) { return annualSourced(day) || Object.hasOwn(dated, day); }
  // Only the build-time timings were verified against both exchanges.
  const jointTimings = new Set(Object.keys(dated));
  const datedWindows = new Map();
  function captureHours(window, captureAt) {
    const day = window?.day, stamp = Date.parse(captureAt);
    const split = Array.isArray(window?.windows) && window.windows.length > 1;
    if (typeof day !== 'string' || !Number.isFinite(stamp) ||
        new Date(stamp + 19800000).toISOString().slice(0, 10) !== day || (!split && (sourced(day) || holidays.has(day)))) return;
    const midnight = Date.parse(day+'T00:00:00+05:30');
    const periods = window.windows === undefined ? [window] : window.windows;
    if (!Array.isArray(periods) || !periods.length) return;
    const minutes = (stamp-midnight)/60000;
    let previous = -1, inSession = false;
    for (const period of periods) {
      const start = period?.startMins, end = period?.endMins;
      if (!Number.isInteger(start) || !Number.isInteger(end) || start <= previous || end <= start || end >= 1440) return;
      if (minutes >= start && minutes < end + 1) inSession = true;
      previous = end;
    }
    if (!inSession || window.startMins !== periods[0].startMins || window.endMins !== previous) return;
    if (window.windows === undefined) return window;
    const hours = {day, startMins:periods[0].startMins, endMins:previous,
      windows:periods.map(({startMins,endMins}) => ({startMins,endMins}))};
    if (periods.length === 2) Object.assign(hours, {breakStart:periods[0].endMins, breakEnd:periods[1].startMins});
    return hours;
  }
  function applyDated(window, captureAt) {
    const observed = captureHours(window, captureAt);
    if (observed && !jointTimings.has(observed.day)) dated[observed.day] = [observed.startMins, observed.endMins];
    if (observed?.windows && !jointTimings.has(observed.day)) datedWindows.set(observed.day, observed);
  }
  function expiryMillis(day, observed) {
    const hours = observed?.day === day ? observed : session(day);
    if (!hours) return NaN;
    const close = special.has(day) || hours.startMins !== 555 ? hours.endMins :
      Math.min(hours.endMins, day >= '2026-12-07' ? 930 : regularClose(day));
    return Date.parse(day + 'T00:00:00+05:30') + close * 60000;
  }
  function expirySession(day, symbol, exchangeWindow) {
    const calendar = session(day), midnight = Date.parse(day+'T00:00:00+05:30');
    if (!Number.isFinite(midnight) || exchangeWindow === null) return null;
    let hours = calendar;
    if (exchangeWindow) {
      const startMins = (exchangeWindow.start-midnight)/60000, endMins = (exchangeWindow.end-midnight)/60000;
      if (!Number.isInteger(startMins) || !Number.isInteger(endMins) ||
          startMins < 0 || endMins <= startMins || endMins >= 1440) return null;
      hours = {...calendar,startMins,endMins};
      if (exchangeWindow.windows !== undefined) {
        const periods = exchangeWindow.windows;
        if (!Array.isArray(periods) || !periods.length || periods[0]?.start !== exchangeWindow.start ||
            periods[periods.length-1]?.end !== exchangeWindow.end) return null;
        let prior = -1;
        hours.windows = [];
        for (const period of periods) {
          const start = (period?.start-midnight)/60000, end = (period?.end-midnight)/60000;
          if (!Number.isInteger(start) || !Number.isInteger(end) || start <= prior || end <= start || end >= 1440) return null;
          hours.windows.push({startMins:start,endMins:end});
          prior = end;
        }
        if (hours.windows.length === 2) {
          hours.breakStart = hours.windows[0].endMins;
          hours.breakEnd = hours.windows[1].startMins;
        }
      }
    } else if (symbol === 'SENSEX' && !jointTimings.has(day) && (!annualSourced(day) || calendar?.label)) {
      // A dated NSE exception alone cannot verify BFO's session.
      return null;
    }
    if (!hours) return null;
    const regular = !hours.label && hours.startMins === 555 && hours.endMins === regularClose(day);
    const segmentEnd = midnight + hours.endMins*60000;
    return {start:midnight + hours.startMins*60000, segmentEnd, hours,
      end:symbol === 'SENSEX' && !regular ? segmentEnd : expiryMillis(day, {...hours,day}),
      regime:day < '2026-08-03' ? 'Pre-CAS' : day < '2026-12-07' ? 'Original CAS' : 'Revised CAS'};
  }
  function apply(calendar) {
    if (!calendar || !/^\d{4}$/.test(calendar.year) || !Array.isArray(calendar.closed)) return;
    const prefix = String(calendar.year) + '-';
    const valid = day => /^\d{4}-\d{2}-\d{2}$/.test(day) && day.startsWith(prefix);
    if (!calendar.closed.every(valid)) return;
    // Retain exchange-confirmed closures when a partial provider list omits a holiday.
    calendar.closed.forEach(day => holidays.add(day));
    for (const [day, window] of Object.entries(calendar.special || {})) {
      if (!valid(day) || !window) continue;
      const midnight = Date.parse(day + 'T00:00:00+05:30');
      const startMins = (Number(window.start_time) - midnight) / 60000;
      const endMins = (Number(window.end_time) - midnight) / 60000;
      if (startMins >= 0 && endMins > startMins && endMins < 1440)
        special.set(day, {...special.get(day), startMins, endMins, label:'SPECIAL SESSION'});
    }
  }
  function session(day) {
    if (!sourced(day)) return null;
    if (Object.hasOwn(dated, day)) {
      const hours = dated[day];
      if (!hours.length) return null;
      if (hours.length === 4) {
        const [startMins,breakStart,breakEnd,endMins] = hours;
        return {startMins,endMins,breakStart,breakEnd,label:'SPECIAL SESSION',
          windows:[{startMins,endMins:breakStart},{startMins:breakEnd,endMins}]};
      }
      const result = {...datedWindows.get(day),startMins:hours[0], endMins:hours[1]};
      if (result.windows?.length > 1 || hours[0] !== 555 || hours[1] !== regularClose(day) ||
          [0,6].includes(new Date(day+'T00:00:00Z').getUTCDay())) result.label = 'SPECIAL SESSION';
      return result;
    }
    if (special.has(day)) return special.get(day);
    const weekday = new Date(day + 'T00:00:00Z').getUTCDay();
    return weekday > 0 && weekday < 6 && !holidays.has(day)
      ? {startMins:555, endMins:regularClose(day)} : null;
  }
  // Match the research publisher. Exclude the training close and include the
  // expiry. Beyond annual coverage, only weekday estimates are available.
  function forecastSessions(through, expiry) {
    const start = Date.parse(through), end = Date.parse(expiry);
    if (!session(through) || !(end > start) || end - start > 3660 * 86400000 ||
        new Date(end).toISOString().slice(0,10) !== expiry) return null;
    let count = 0;
    for (let t = start + 86400000; t <= end; t += 86400000) {
      const date = new Date(t), day = date.toISOString().slice(0,10);
      // The annual notice establishes a trading date even before the
      // exchange publishes the special session hours and settlement clock.
      const specialDay = annual[day.slice(0,4)]?.muhurat === day;
      if (annualSourced(day) ? session(day) || specialDay : ![0,6].includes(date.getUTCDay())) count++;
      if (count > 265) return null;
    }
    return count || null;
  }
  function previous(day) {
    if (!sourced(day)) return null;
    for (let i = 1; i <= 14; i++) {
      const stamp = Date.parse(day) - i * 86400000;
      if (!Number.isFinite(stamp)) return null;
      const prior = new Date(stamp).toISOString().slice(0, 10);
      if (!sourced(prior)) return null;
      if (session(prior)) return prior;
    }
    return null;
  }
  function history(rows, includeObserved = false) {
    if (!rows.length) return [];
    const values = new Map(rows.map(row => [row.d,row]));
    const result = [];
    for (let ts = Date.parse(rows[0].d); ts <= Date.parse(rows.at(-1).d); ts += 86400000) {
      const date = new Date(ts), day = date.toISOString().slice(0,10);
      if (session(day) || (includeObserved && values.has(day))) result.push(values.get(day) || {d:day, l:date.toLocaleDateString('en-GB',
        {day:'2-digit',month:'short',timeZone:'UTC'})});
    }
    return result;
  }
  // Freeze the reader's effective calendar, including closed days and session breaks.
  // An absent date is unverified, which differs from an exchange-confirmed closure.
  function rollingCalendar() {
    const result = {};
    function add(day) {
      const h = session(day);
      result[day] = !h ? null : h.breakStart == null ? [h.startMins,h.endMins]
        : [h.startMins,h.endMins,h.breakStart,h.breakEnd];
    }
    const end = Date.UTC(lastSourcedYear+1,0,1);
    for (let t=Date.UTC(2022,0,1); t<end; t+=86400000) add(new Date(t).toISOString().slice(0,10));
    Object.keys(dated).sort().forEach(add);
    return result;
  }
  return {apply, applyDated, captureHours, session, previous, history, expiryMillis, expirySession, sourced, annualSourced, forecastSessions, rollingCalendar};
})();

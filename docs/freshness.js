// Tells readers how current the data is.
// The nightly job writes output/status.js (var dataStatus = {...}) only after a
// fully successful run. If that is more than 48 hours old, or missing, the page
// shows a banner so nobody mistakes old data for current. Tested in test_freshness.py.

var STALE_AFTER_HOURS = 48;

function freshness(status, nowMs) {
	var last = status && Date.parse(status.last_success);
	if (!last || isNaN(last)) {
		return { stale: true, updatedText: null };
	}
	// Show the date as it was in Michigan when the run finished.
	var updatedText = new Date(last).toLocaleDateString('en-US', {
		timeZone: 'America/Detroit', year: 'numeric', month: 'long', day: 'numeric'
	});
	return { stale: (nowMs - last) > STALE_AFTER_HOURS * 3600 * 1000, updatedText: updatedText };
}

function showFreshness() {
	var status = (typeof dataStatus !== 'undefined') ? dataStatus : null;
	var result = freshness(status, Date.now());
	var lines = document.querySelectorAll('.data-updated');
	for (var i = 0; i < lines.length; i++) {
		lines[i].textContent = result.updatedText ? 'Data updated ' + result.updatedText + '.' : '';
	}
	var banner = document.getElementById('stale-banner');
	if (banner && result.stale) {
		var since = result.updatedText ? ' since ' + result.updatedText : '';
		banner.querySelector('.stale-since').textContent = since;
		banner.style.display = 'block';
	}
	return result;
}

if (typeof module !== 'undefined') {
	module.exports = { freshness: freshness };
} else {
	document.addEventListener('DOMContentLoaded', showFreshness);
}

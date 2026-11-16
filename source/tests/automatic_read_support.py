"""Exercise the normal recovery wakeup; no private refresh APIs or hidden controls."""


def wake_reader(page):
    page.wait_for_function("""() => {
        const state = document.querySelector('#page-root')?.dataset || {};
        return state.analysisFetchState !== 'reading' && state.structureFetchState !== 'reading'
            && state.btcFetchState !== 'reading';
    }""")
    page.evaluate("window.dispatchEvent(new Event('online'))")
    page.wait_for_timeout(50)

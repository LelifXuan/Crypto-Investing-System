"""Test-only mounts for preserved archive/replay tools retired from the main UI.

These intercept static modules in the test browser only. Production routes never
import this harness; normal-user coverage must not install it. This preserves
the old rule/transport/component regression tests without restoring their menus.
"""

from urllib.parse import urlsplit

IMPORTS = """
import { createStrategyContracts } from "./research/strategy_contracts/index.js";
import { createSourceAudit } from "./research/source_audit.js";
import { createReadingArchive } from "./research/readings.js";
"""
MOUNT = """
      strategies=createStrategyContracts(root.querySelector('.research-workbench'),()=>state);
      audit=createSourceAudit(root.querySelector('#research-source-audit'),()=>state);
      readings=createReadingArchive(root.querySelector('#research-readings'),()=>state,{
        onVisibilityChange:opened=>{
          root.querySelector('.research-workbench').dataset.researchView=opened?'archive':'current';
          if(!opened&&location.hash==='#readings')history.replaceState(history.state,'',location.pathname+location.search);
        },
      });
"""


def component_source(path, source):
    if path.endswith("/pages/research.js"):
        source = IMPORTS + source
        source = source.replace(
            "      fibonacci = createFibonacci(", MOUNT + "\n      fibonacci = createFibonacci("
        )
        source = source.replace(
            'if (section !== "coverage" || !state.active) return;',
            'if (!["coverage","readings"].includes(section) || !state.active) return;',
        )
        source = source.replace(
            'if (location.hash === "#coverage") jump("coverage", false);',
            (
                'if (["#coverage","#readings"].includes(location.hash)) jump(locat'
                "ion.hash.slice(1),false);"
            ),
        )
        source = source.replace(
            'let pendingSection = location.hash === "#coverage" ? "coverage" : null;',
            (
                'let pendingSection = ["#coverage","#readings"].includes(location.'
                "hash)?location.hash.slice(1):null;"
            ),
        )
        source = source.replace(
            "      render(); void reload(); schedulePeriodic();",
            (
                '      commands?.register({id:"research:readings",label:"查看判断留档",r'
                'un:()=>jump("readings")});\n      render(); void reload(); schedul'
                "ePeriodic();"
            ),
        )
    elif path.endswith("/research/view.js"):
        source = source.replace(
            '${interpretation}<button type="button" '
            'data-research-jump="coverage">查看相关数据</button>',
            "${interpretation}${values}",
        )
        source = source.replace("${evidenceHTML(state,{detailsOnly:true})}", "")
        source = (
            'import { compressionActionsHTML } from "./compression_presentatio'
            'n.js";\nimport { fomcPanelHTML } from "./fomc_presentation.js";\n'
        ) + source
        source = source.replace(
            '<section id="research-coverage"',
            (
                '<section id="research-source-audit" class="research-source-audit" '
                "hidden></section><section id="
                '"research-readings" class="research-plans" hidden></section><sect'
                'ion id="research-coverage"'
            ),
            1,
        )
        source = source.replace(
            '<a href="/monitoring-page" data-page-link="monitoring-overview">返回监控总览</a>',
            '<button type="button" data-research-strategy>条件策略</button>',
            1,
        )
        source = source.replace(
            "${toggle}</div></div>",
            (
                '<button type="button" data-research-jump="readings">判断留档</button>'
                "${toggle}</div></div>"
            ),
            1,
        )
        reason = (
            "${readingReasonsHTML(r.reasons,{compression:r.compressionContext,"
            "participation:r.participationContext,policy:r.fomcPolicy})}"
        )
        source = source.replace(reason, reason + "${compressionActionsHTML(state)}")
        source = source.replace(
            "${interpretation}${values}",
            (
                "${interpretation}${fomcPanelHTML(r.fomcPolicy,{open:state.fomcDet"
                "ails,reading:state.fomcReading,error:state.fomcContextError})}${v"
                "alues}"
            ),
        )
        controls = {
            "<p data-onchain-verification": (
                '<button type="button" id="research-onchain-verify" data-onchain-v'
                'erify="${e(onchain.publication_attempt_id)}" ${state.onchainVerif'
                'ying?"disabled":""}>核验链上转移原文</button>'
            ),
            "<p data-macro-verification": (
                "${macro.sources.filter(s=>s.publication_attempt_id).map(s=>`<butt"
                'on type="button" data-macro-verify="${e(s.publication_attempt_id)'
                '}" ${state.macroVerifying?"disabled":""}>${s.source==="fed_policy"?'
                '"核验政策原文":"核验预期原文"}</button>`).join("'
                '")}'
            ),
            '<p role="status" data-eth-staking-verification': (
                '<button type="button" data-eth-staking-verify="${e(staking.public'
                'ation_attempt_id)}" ${state.ethStakingVerifying?"disabled":""}>核验'
                "质押状态原文</button>"
            ),
            '<p role="status" data-eth-withdrawals-verification': (
                '<button type="button" data-eth-withdrawals-verify="${e(withdrawal'
                's.publication_attempt_id)}" ${state.ethWithdrawalsVerifying?"disa'
                'bled":""}>核验实际提款原文</button>'
            ),
        }
        for needle, button in controls.items():
            source = source.replace(needle, button + needle)
        source = source.replace(
            '<div class="research-plan-actions"></div>',
            (
                '<div class="research-plan-actions">${state.liquidity?.sources.fil'
                'ter(s=>s.record&&s.attempt_id).map(s=>`<button type="button" data'
                '-liquidity-verify="${e(s.attempt_id)}" ${state.liquidityVerifying'
                '?"disabled":""}>${s.kind==="book"?"核验盘口原文":"核验成交原文"}</button>`).j'
                'oin("")||""}</div>'
            ),
        )
        source = source.replace(
            "${interpretation}${fomcPanelHTML",
            (
                '<button type="button" data-source-audit>核对采集原文</button>${interpre'
                "tation}${fomcPanelHTML"
            ),
        )
    return source


def install_retained_components(page):
    if getattr(page, "_retained_research_components", False):
        return
    page._retained_research_components = True

    def route(call):
        response = call.fetch()
        call.fulfill(
            response=response,
            body=component_source(urlsplit(call.request.url).path, response.text()),
        )

    page.route("**/static/pages/research.js*", route)
    page.route("**/static/pages/research/view.js*", route)


async def install_retained_components_async(page):
    async def route(call):
        response = await call.fetch()
        await call.fulfill(
            response=response,
            body=component_source(urlsplit(call.request.url).path, await response.text()),
        )

    await page.route("**/static/pages/research.js*", route)
    await page.route("**/static/pages/research/view.js*", route)

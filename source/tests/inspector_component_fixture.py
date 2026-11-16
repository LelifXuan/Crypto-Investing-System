"""Test-only host for the shared inspector; no product page requires a drawer."""


def mount_inspector_fixture(page):
    page.evaluate("""async () => {
      const {createWorkbenchState} =
        await import('/static/core/workbenchState.js?v=operator-core-1');
      const {mountInspector} = await import('/static/ui/inspector.js?v=operator-core-1');
      const {mountWorkbenchUrlState} = await import('/static/core/workbenchUrlState.js');
      const root = document.querySelector('#page-root');
      root.innerHTML = `<div class="workbench-page-layout">
        <section class="workbench-primary" style="min-height:700px">
          <button id="component-open" data-workbench-id="fixture:funding">打开组件测试详情</button>
          <button id="component-preview" data-workbench-id="fixture:oi">预览另一测试项</button>
        </section>
        <aside id="component-inspector" class="workbench-inspector" hidden></aside></div>`;
      const state = createWorkbenchState({scopeId:'component-test'});
      const registry = new Map([
        ['fixture:funding',{id:'fixture:funding',title:'组件资金费率',type:'fixture',current:{label:'测试值',value:'0.01'}}],
        ['fixture:oi',{id:'fixture:oi',title:'组件OI',type:'fixture',current:{label:'测试值',value:'42'}}]
      ]);
      const inspector = mountInspector(root.querySelector('aside'),{
        state,returnFocus:()=>root.querySelector('#component-open')});
      const url = mountWorkbenchUrlState(state,registry,{fallbackId:'component-open'});
      const controller = new AbortController();
      const {signal}=controller;
      for(const button of root.querySelectorAll('button[data-workbench-id]')) {
        const item=registry.get(button.dataset.workbenchId);
        button.addEventListener('click',()=>state.select(item,{trigger:button}),{signal});
        button.addEventListener('pointerover',()=>state.preview(item),{signal});
        button.addEventListener('pointerout',()=>state.clearPreview(),{signal});
      }
      window.inspectorComponentFixture={destroy(){controller.abort();inspector.destroy();url.destroy();state.destroy();}};
      url.dataReady();
    }""")

/* kura.js — Modal de Exclusão 2FA + Motor Client-Side de Grade de Itens, Totais e Parcelas */
(function () {
  const modal = document.getElementById('modal-exclusao-2fa');
  const form = document.getElementById('form-exclusao-2fa');
  const selectSA = document.getElementById('exc-super-admin');
  const desc = document.getElementById('exc-descricao');
  const volta = document.getElementById('exc-volta');
  const btnCancelar = document.getElementById('exc-cancelar');

  if (btnCancelar && modal) {
    btnCancelar.addEventListener('click', () => modal.close());
  }

  window.abrirExclusao2FA = async function ({ tabela, id, rotulo, redirect }) {
    if (!modal || !form) return;
    form.action = `/exclusao/${encodeURIComponent(tabela)}/${encodeURIComponent(id)}`;
    if (desc) desc.textContent = `Você está prestes a excluir ${rotulo || ('registro #' + id)} (Soft Delete auditado).`;
    if (volta) volta.value = redirect || window.location.pathname;

    if (selectSA) {
      selectSA.innerHTML = '<option value="">Carregando Super Admins...</option>';
      try {
        const res = await fetch('/exclusao/super-admins', { credentials: 'same-origin' });
        const data = await res.json();
        const lista = data.super_admins || [];
        if (!lista.length) {
          selectSA.innerHTML = '<option value="">Nenhum SUPER_ADMIN com 2FA ativo</option>';
        } else {
          selectSA.innerHTML = lista
            .map((sa) => `<option value="${sa.id}">${sa.name} (${sa.email})</option>`)
            .join('');
        }
      } catch (_e) {
        selectSA.innerHTML = '<option value="">Erro ao carregar lista</option>';
      }
    }
    modal.showModal();
  };

  // ---------- Motor Financeiro Client-Side (Grade + 5 Totais + Recálculo de Parcelas) ----------
  function round2(n) {
    return Math.round((Number(n) + Number.EPSILON) * 100) / 100;
  }

  window.KuraFinanceiro = {
    calcularTotais(itens, descontos, outrasDespesas) {
      let numeroItens = 0;
      let totalItens = 0;
      for (const it of itens) {
        const q = Number(it.quantity) || 0;
        const u = Number(it.unit_price) || 0;
        numeroItens += q;
        totalItens = round2(totalItens + round2(q * u));
      }
      const desc = round2(descontos || 0);
      const desp = round2(outrasDespesas || 0);
      const totalVenda = Math.max(0, round2(totalItens + desp - desc));
      return { numeroItens, descontos: desc, outrasDespesas: desp, totalItens, totalVenda };
    },

    recalcularParcelas(totalVenda, parcelas) {
      const total = round2(totalVenda);
      const travadas = parcelas.filter((p) => p.is_locked_manual);
      const livres = parcelas.filter((p) => !p.is_locked_manual);
      const somaTravadas = round2(travadas.reduce((acc, p) => acc + round2(p.amount), 0));
      if (!livres.length) return parcelas;
      const restante = Math.max(0, round2(total - somaTravadas));
      const cada = round2(restante / livres.length);
      let alocado = 0;
      let idx = 0;
      return parcelas.map((p) => {
        if (p.is_locked_manual) return { ...p, amount: round2(p.amount) };
        idx += 1;
        const val = idx < livres.length ? cada : round2(restante - alocado);
        alocado = round2(alocado + val);
        return { ...p, amount: val };
      });
    },
  };

  // ---------- Máscaras em tempo real (CPF, CNPJ, Telefone) e helpers de Modal ----------
  function soDigitos(v) {
    return String(v || '').replace(/\D/g, '');
  }

  function formatarCPF(v) {
    const d = soDigitos(v).slice(0, 11);
    if (d.length <= 3) return d;
    if (d.length <= 6) return `${d.slice(0, 3)}.${d.slice(3)}`;
    if (d.length <= 9) return `${d.slice(0, 3)}.${d.slice(3, 6)}.${d.slice(6)}`;
    return `${d.slice(0, 3)}.${d.slice(3, 6)}.${d.slice(6, 9)}-${d.slice(9)}`;
  }

  function formatarCNPJ(v) {
    const d = soDigitos(v).slice(0, 14);
    if (d.length <= 2) return d;
    if (d.length <= 5) return `${d.slice(0, 2)}.${d.slice(2)}`;
    if (d.length <= 8) return `${d.slice(0, 2)}.${d.slice(2, 5)}.${d.slice(5)}`;
    if (d.length <= 12) return `${d.slice(0, 2)}.${d.slice(2, 5)}.${d.slice(5, 8)}/${d.slice(8)}`;
    return `${d.slice(0, 2)}.${d.slice(2, 5)}.${d.slice(5, 8)}/${d.slice(8, 12)}-${d.slice(12)}`;
  }

  function formatarTelefone(v) {
    const d = soDigitos(v).slice(0, 11);
    if (!d) return '';
    if (d.length <= 2) return `(${d}`;
    if (d.length <= 6) return `(${d.slice(0, 2)}) ${d.slice(2)}`;
    if (d.length <= 10) return `(${d.slice(0, 2)}) ${d.slice(2, 6)}-${d.slice(6)}`;
    return `(${d.slice(0, 2)}) ${d.slice(2, 7)}-${d.slice(7)}`;
  }

  window.KuraMascaras = { formatarCPF, formatarCNPJ, formatarTelefone };

  window.abrirModal = function (id) {
    const dlg = document.getElementById(id);
    if (dlg && dlg.showModal) dlg.showModal();
  };
  window.fecharModal = function (id) {
    const dlg = document.getElementById(id);
    if (dlg && dlg.close) dlg.close();
  };

  // Fecha modais ao clicar no fundo escurecido (backdrop)
  document.addEventListener('click', (e) => {
    if (e.target && e.target.tagName === 'DIALOG' && e.target.classList.contains('kura-modal')) {
      const rect = e.target.getBoundingClientRect();
      const fora = e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom;
      if (fora) e.target.close();
    }
  });

  // Liga máscaras automáticas em inputs com data-mask="cpf" | "telefone"
  document.querySelectorAll('input[data-mask="cpf"]').forEach((el) => {
    el.maxLength = 14;
    el.addEventListener('input', () => { el.value = formatarCPF(el.value); });
  });
  document.querySelectorAll('input[data-mask="telefone"]').forEach((el) => {
    el.maxLength = 15;
    el.addEventListener('input', () => { el.value = formatarTelefone(el.value); });
  });

  // ---------- Componente Reutilizável: Autocomplete Cliente + Grade Bling + Totais + Parcelas ----------
  function parseNum(v) {
    const s = String(v || '').trim().replace(/\./g, '').replace(',', '.');
    const n = Number(s);
    return Number.isFinite(n) ? n : 0;
  }
  function fmtBRL(n) {
    return Number(n || 0).toFixed(2).replace('.', ',');
  }

  window.iniciarGradeComercial = function (rootId) {
    const root = document.getElementById(rootId);
    if (!root) return;

    // 1. Autocomplete de Cliente (Nome ou CPF/CNPJ)
    const cliBusca = root.querySelector('[data-cli-busca]');
    const cliId = root.querySelector('[data-cli-id]');
    const cliMenu = root.querySelector('[data-cli-menu]');
    let cliTimer = null;

    async function buscarClientes(termo) {
      try {
        const res = await fetch(`/clientes/buscar?q=${encodeURIComponent(termo)}`, { credentials: 'same-origin' });
        const data = await res.json();
        const lista = data.clientes || [];
        if (!lista.length) {
          cliMenu.innerHTML = '<div class="ac-opt"><div class="ac-opt-sub">Nenhum cliente encontrado (vazio usa Consumidor Final)</div></div>';
        } else {
          cliMenu.innerHTML = lista.map((c) => `
            <div class="ac-opt" data-id="${c.id}" data-nome="${String(c.name).replace(/"/g, '&quot;')}">
              <div class="ac-opt-title">${c.name}${c.is_system_default ? ' (Padrão)' : ''}</div>
              <div class="ac-opt-sub">${c.document ? c.document + ' · ' : ''}Cód.: ${c.code}</div>
            </div>
          `).join('');
          cliMenu.querySelectorAll('.ac-opt[data-id]').forEach((opt) => {
            opt.addEventListener('mousedown', (ev) => {
              ev.preventDefault();
              cliId.value = opt.dataset.id;
              cliBusca.value = opt.dataset.nome;
              cliMenu.classList.remove('aberto');
            });
          });
        }
        cliMenu.classList.add('aberto');
      } catch (_e) {}
    }

    if (cliBusca && cliMenu) {
      cliBusca.addEventListener('focus', () => buscarClientes(cliBusca.value));
      cliBusca.addEventListener('input', () => {
        if (!cliBusca.value.trim()) cliId.value = '';
        clearTimeout(cliTimer);
        cliTimer = setTimeout(() => buscarClientes(cliBusca.value), 160);
      });
      cliBusca.addEventListener('blur', () => setTimeout(() => cliMenu.classList.remove('aberto'), 150));
    }

    // 2. Grade de Itens estilo Bling (código, descrição ou GTIN/leitor de código de barras)
    const linhasBox = root.querySelector('[data-linhas]');
    const btnAdd = root.querySelector('[data-add-linha]');
    const hiddenItens = root.querySelector('[data-itens-json]');
    const inpNumItens = root.querySelector('[data-tot-num]');
    const inpDesc = root.querySelector('[data-tot-desc]');
    const inpDesp = root.querySelector('[data-tot-desp]');
    const inpTotItens = root.querySelector('[data-tot-itens]');
    const inpTotVenda = root.querySelector('[data-tot-venda]');

    const linhas = [];

    function recalcularTotais() {
      const validos = linhas.filter((l) => l.item_id && l.quantity > 0);
      const t = window.KuraFinanceiro.calcularTotais(
        validos,
        parseNum(inpDesc ? inpDesc.value : 0),
        parseNum(inpDesp ? inpDesp.value : 0),
      );
      if (inpNumItens) inpNumItens.value = t.numeroItens;
      if (inpTotItens) inpTotItens.value = 'R$ ' + fmtBRL(t.totalItens);
      if (inpTotVenda) inpTotVenda.value = 'R$ ' + fmtBRL(t.totalVenda);
      if (hiddenItens) {
        hiddenItens.value = JSON.stringify(validos.map((l) => ({
          item_id: l.item_id,
          code: l.code,
          description: l.description,
          quantity: l.quantity,
          unit_price: l.unit_price,
        })));
      }
      root.dispatchEvent(new CustomEvent('kura:total-alterado', { detail: { totalVenda: t.totalVenda } }));
    }

    function renderLinhas(focarUltima = false) {
      linhasBox.innerHTML = '';
      linhas.forEach((linha, idx) => {
        const row = document.createElement('div');
        row.className = 'bling-row';
        row.innerHTML = `
          <div class="bling-idx">${idx + 1}</div>
          <div class="ac-wrap">
            <input type="text" class="bling-cell first" data-f="desc" placeholder="Pesquise por código, descrição ou GTIN" value="${String(linha.description || '').replace(/"/g, '&quot;')}" autocomplete="off">
            <div class="ac-menu" data-f="menu"></div>
          </div>
          <input type="text" class="bling-cell" data-f="code" value="${String(linha.code || '').replace(/"/g, '&quot;')}" placeholder="Código">
          <input type="text" class="bling-cell" data-f="qty" inputmode="decimal" value="${linha.quantity ? fmtBRL(linha.quantity) : '1,00'}">
          <input type="text" class="bling-cell" data-f="unit" inputmode="decimal" value="${fmtBRL(linha.unit_price)}">
          <input type="text" class="bling-cell" data-f="tot" inputmode="decimal" value="${fmtBRL(linha.total_price)}">
          <button type="button" class="bling-del" title="Remover item" aria-label="Remover item">🗑</button>
        `;

        const elDesc = row.querySelector('[data-f="desc"]');
        const elMenu = row.querySelector('[data-f="menu"]');
        const elCode = row.querySelector('[data-f="code"]');
        const elQty = row.querySelector('[data-f="qty"]');
        const elUnit = row.querySelector('[data-f="unit"]');
        const elTot = row.querySelector('[data-f="tot"]');
        const elDel = row.querySelector('.bling-del');

        function selecionarItem(it, viaLeitor = false) {
          linha.item_id = it.id;
          linha.code = it.code;
          linha.description = it.name;
          linha.quantity = linha.quantity > 0 ? linha.quantity : 1;
          linha.unit_price = Number(it.sale_price || 0);
          linha.total_price = round2(linha.quantity * linha.unit_price);
          elDesc.value = linha.description;
          elCode.value = linha.code;
          elQty.value = fmtBRL(linha.quantity);
          elUnit.value = fmtBRL(linha.unit_price);
          elTot.value = fmtBRL(linha.total_price);
          elMenu.classList.remove('aberto');
          recalcularTotais();
          if (viaLeitor) {
            adicionarLinha(true);
          }
        }

        let itemTimer = null;
        async function buscarItens(termo, autoEnter = false) {
          try {
            const res = await fetch(`/itens/buscar?q=${encodeURIComponent(termo)}`, { credentials: 'same-origin' });
            const data = await res.json();
            const lista = data.itens || [];
            // Suporte a leitor de código de barras (GTIN/código exato + Enter)
            if (autoEnter && lista.length) {
              const exato = lista.find(
                (x) => (x.gtin && x.gtin === termo.trim()) || x.code.toLowerCase() === termo.trim().toLowerCase(),
              ) || (lista.length === 1 ? lista[0] : null);
              if (exato) {
                selecionarItem(exato, true);
                return;
              }
            }
            if (!lista.length) {
              elMenu.innerHTML = '<div class="ac-opt"><div class="ac-opt-sub">Nenhum produto ou serviço encontrado</div></div>';
            } else {
              elMenu.innerHTML = lista.map((it, i) => `
                <div class="ac-opt" data-idx="${i}">
                  <div class="ac-opt-title">${it.name}</div>
                  <div class="ac-opt-sub">Cód.: ${it.code}${it.gtin ? ' · GTIN: ' + it.gtin : ''} · ${it.type === 'PRODUCT' ? 'Saldo em estoque: ' + it.stock_quantity : 'Serviço'} · R$ ${fmtBRL(it.sale_price)}</div>
                </div>
              `).join('');
              elMenu.querySelectorAll('.ac-opt[data-idx]').forEach((opt) => {
                opt.addEventListener('mousedown', (ev) => {
                  ev.preventDefault();
                  selecionarItem(lista[Number(opt.dataset.idx)], false);
                });
              });
            }
            elMenu.classList.add('aberto');
          } catch (_e) {}
        }

        elDesc.addEventListener('focus', () => buscarItens(elDesc.value));
        elDesc.addEventListener('input', () => {
          linha.description = elDesc.value;
          clearTimeout(itemTimer);
          itemTimer = setTimeout(() => buscarItens(elDesc.value, false), 150);
        });
        elDesc.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter') {
            ev.preventDefault();
            buscarItens(elDesc.value, true);
          }
        });
        elDesc.addEventListener('blur', () => setTimeout(() => elMenu.classList.remove('aberto'), 160));

        elCode.addEventListener('input', () => { linha.code = elCode.value; recalcularTotais(); });
        elQty.addEventListener('input', () => {
          linha.quantity = Math.max(0, parseNum(elQty.value));
          linha.total_price = round2(linha.quantity * linha.unit_price);
          elTot.value = fmtBRL(linha.total_price);
          recalcularTotais();
        });
        elUnit.addEventListener('input', () => {
          linha.unit_price = Math.max(0, parseNum(elUnit.value));
          linha.total_price = round2(linha.quantity * linha.unit_price);
          elTot.value = fmtBRL(linha.total_price);
          recalcularTotais();
        });
        elTot.addEventListener('input', () => {
          linha.total_price = Math.max(0, parseNum(elTot.value));
          if (linha.quantity > 0) {
            linha.unit_price = round2(linha.total_price / linha.quantity);
            elUnit.value = fmtBRL(linha.unit_price);
          }
          recalcularTotais();
        });
        elDel.addEventListener('click', () => {
          linhas.splice(idx, 1);
          if (!linhas.length) linhas.push({ item_id: null, code: '', description: '', quantity: 1, unit_price: 0, total_price: 0 });
          renderLinhas(false);
          recalcularTotais();
        });

        linhasBox.appendChild(row);
        if (focarUltima && idx === linhas.length - 1) {
          setTimeout(() => elDesc.focus(), 20);
        }
      });
    }

    function adicionarLinha(focar = true) {
      linhas.push({ item_id: null, code: '', description: '', quantity: 1, unit_price: 0, total_price: 0 });
      renderLinhas(focar);
      recalcularTotais();
    }

    if (btnAdd) btnAdd.addEventListener('click', () => adicionarLinha(true));
    if (inpDesc) inpDesc.addEventListener('input', recalcularTotais);
    if (inpDesp) inpDesp.addEventListener('input', recalcularTotais);

    // 3. Grade de Pagamentos Mistos estilo Bling (À vista, Depósito, Duplicata)
    // Usa data e fuso horário local do navegador!
    const payBox = root.querySelector('[data-parcelas-box]');
    const btnAddPay = root.querySelector('[data-add-parcela]');
    const hiddenPay = root.querySelector('[data-parcelas-json]');
    const payStatus = root.querySelector('[data-pay-status]');
    const parcelas = [];
    let totalAtual = 0;

    function hojeLocalISO(offsetDias = 0) {
      const d = new Date();
      d.setHours(12, 0, 0, 0);
      d.setDate(d.getDate() + Number(offsetDias || 0));
      const y = d.getFullYear();
      const m = String(d.getMonth() + 1).padStart(2, '0');
      const day = String(d.getDate()).padStart(2, '0');
      return `${y}-${m}-${day}`;
    }

    function diffDiasHoje(isoStr) {
      if (!isoStr) return 0;
      const hoje = new Date();
      hoje.setHours(12, 0, 0, 0);
      const [y, m, d] = isoStr.split('-').map(Number);
      const alvo = new Date(y, (m || 1) - 1, d || 1, 12, 0, 0, 0);
      return Math.round((alvo - hoje) / 86400000);
    }

    function dividirComPrimeiroCentavo() {
      if (!parcelas.length) return;
      const totalCent = Math.round(totalAtual * 100);
      const travadas = parcelas.filter((p) => p.is_locked_manual);
      const livres = parcelas.filter((p) => !p.is_locked_manual);
      const somaTravCent = travadas.reduce((acc, p) => acc + Math.round(Number(p.amount || 0) * 100), 0);
      if (livres.length) {
        const restCent = Math.max(0, totalCent - somaTravCent);
        const base = Math.floor(restCent / livres.length);
        const resto = restCent - base * livres.length;
        let primeiro = true;
        for (const p of parcelas) {
          if (!p.is_locked_manual) {
            const c = primeiro ? base + resto : base;
            primeiro = false;
            p.amount = c / 100;
          }
        }
      }
    }

    function sincronizarPayHidden() {
      if (hiddenPay) {
        hiddenPay.value = JSON.stringify(parcelas.map((p) => ({
          days: p.days,
          due_date: p.due_date,
          amount: Number(p.amount || 0).toFixed(2),
          payment_method: p.payment_method,
          notes: p.notes || '',
          is_locked_manual: !!p.is_locked_manual,
        })));
      }
      if (payStatus) {
        if (!parcelas.length) {
          payStatus.textContent = 'Sem pagamento definido';
          payStatus.style.color = '#64748B';
          return;
        }
        const soma = round2(parcelas.reduce((a, p) => a + Number(p.amount || 0), 0));
        const diff = round2(totalAtual - soma);
        if (Math.abs(diff) < 0.005 && totalAtual > 0) {
          payStatus.textContent = `✓ Soma dos pagamentos bate exatamente (R$ ${fmtBRL(soma)})`;
          payStatus.style.color = '#166534';
        } else {
          payStatus.textContent = `⚠ Soma R$ ${fmtBRL(soma)} difere do total R$ ${fmtBRL(totalAtual)} (diferença: R$ ${fmtBRL(diff)})`;
          payStatus.style.color = '#DC2626';
        }
      }
    }

    function renderParcelas() {
      if (!payBox) return;
      payBox.innerHTML = '';
      parcelas.forEach((p, idx) => {
        const row = document.createElement('div');
        row.className = 'pay-row';
        row.innerHTML = `
          <div class="bling-idx">${idx + 1}</div>
          <input type="number" class="bling-cell first" data-p="days" value="${p.days}">
          <input type="date" class="bling-cell" data-p="date" value="${p.due_date}">
          <input type="text" class="bling-cell" data-p="amt" inputmode="decimal" value="${fmtBRL(p.amount)}">
          <select class="bling-cell" data-p="forma">
            <option value="CASH"${p.payment_method === 'CASH' ? ' selected' : ''}>À vista</option>
            <option value="DEPOSIT"${p.payment_method === 'DEPOSIT' ? ' selected' : ''}>Depósito</option>
            <option value="DUPLICATE"${p.payment_method === 'DUPLICATE' ? ' selected' : ''}>Duplicata</option>
          </select>
          <input type="text" class="bling-cell" data-p="notes" value="${String(p.notes || '').replace(/"/g, '&quot;')}" placeholder="Observação">
          <button type="button" class="bling-del" title="Remover parcela">🗑</button>
        `;
        const elDays = row.querySelector('[data-p="days"]');
        const elDate = row.querySelector('[data-p="date"]');
        const elAmt = row.querySelector('[data-p="amt"]');
        const elForma = row.querySelector('[data-p="forma"]');
        const elNotes = row.querySelector('[data-p="notes"]');
        const elDel = row.querySelector('.bling-del');

        elDays.addEventListener('input', () => {
          p.days = Number(elDays.value || 0);
          p.due_date = hojeLocalISO(p.days);
          elDate.value = p.due_date;
          sincronizarPayHidden();
        });
        elDate.addEventListener('change', () => {
          p.due_date = elDate.value;
          p.days = diffDiasHoje(p.due_date);
          elDays.value = p.days;
          sincronizarPayHidden();
        });
        elAmt.addEventListener('change', () => {
          p.amount = Math.max(0, parseNum(elAmt.value));
          p.is_locked_manual = true;
          dividirComPrimeiroCentavo();
          renderParcelas();
        });
        elForma.addEventListener('change', () => {
          p.payment_method = elForma.value;
          if (p.payment_method === 'CASH') {
            p.days = 0;
            p.due_date = hojeLocalISO(0);
            elDays.value = 0;
            elDate.value = p.due_date;
          }
          sincronizarPayHidden();
        });
        elNotes.addEventListener('input', () => {
          p.notes = elNotes.value;
          sincronizarPayHidden();
        });
        elDel.addEventListener('click', () => {
          parcelas.splice(idx, 1);
          parcelas.forEach((x) => { x.is_locked_manual = false; });
          dividirComPrimeiroCentavo();
          renderParcelas();
        });
        payBox.appendChild(row);
      });
      sincronizarPayHidden();
    }

    function adicionarParcela() {
      const idx = parcelas.length;
      const diasPadrao = idx === 0 ? 0 : idx * 30;
      const formaPadrao = idx === 0 ? 'CASH' : 'DUPLICATE';
      parcelas.forEach((x) => { x.is_locked_manual = false; });
      parcelas.push({
        days: diasPadrao,
        due_date: hojeLocalISO(diasPadrao),
        amount: 0,
        payment_method: formaPadrao,
        notes: '',
        is_locked_manual: false,
      });
      dividirComPrimeiroCentavo();
      renderParcelas();
    }

    if (btnAddPay) btnAddPay.addEventListener('click', adicionarParcela);

    root.addEventListener('kura:total-alterado', (ev) => {
      totalAtual = Number((ev.detail && ev.detail.totalVenda) || 0);
      if (payBox && parcelas.length) {
        dividirComPrimeiroCentavo();
        renderParcelas();
      }
    });

    // API para resetar (Novo) ou preencher (Editar) o modal
    window.KuraGrades = window.KuraGrades || {};
    window.KuraGrades[rootId] = {
      resetar() {
        if (cliId) cliId.value = '';
        if (cliBusca) cliBusca.value = '';
        if (inpDesc) inpDesc.value = '0,00';
        if (inpDesp) inpDesp.value = '0,00';
        linhas.length = 0;
        parcelas.length = 0;
        adicionarLinha(false);
        if (payBox) adicionarParcela();
      },
      carregar(dados) {
        if (cliId) cliId.value = dados.customer_id || '';
        if (cliBusca) cliBusca.value = dados.customer_name || '';
        if (inpDesc) inpDesc.value = fmtBRL(dados.discount_amount || 0);
        if (inpDesp) inpDesp.value = fmtBRL(dados.other_expenses || 0);
        linhas.length = 0;
        (dados.itens || []).forEach((it) => {
          linhas.push({
            item_id: it.item_id,
            code: it.code,
            description: it.description,
            quantity: Number(it.quantity || 1),
            unit_price: Number(it.unit_price || 0),
            total_price: Number(it.total_price || 0),
          });
        });
        if (!linhas.length) linhas.push({ item_id: null, code: '', description: '', quantity: 1, unit_price: 0, total_price: 0 });
        renderLinhas(false);
        recalcularTotais();
        if (payBox) {
          parcelas.length = 0;
          (dados.planned_payments || []).forEach((p) => {
            parcelas.push({
              days: Number(p.days || diffDiasHoje(p.due_date)),
              due_date: p.due_date || hojeLocalISO(0),
              amount: Number(p.amount || 0),
              payment_method: p.payment_method || 'CASH',
              notes: p.notes || '',
              is_locked_manual: !!p.is_locked_manual,
            });
          });
          if (!parcelas.length) adicionarParcela();
          else renderParcelas();
        }
      },
    };

    // Inicia com 1 linha de item e (se aplicável) 1 parcela pronta
    adicionarLinha(false);
    if (payBox) adicionarParcela();
  };
})();

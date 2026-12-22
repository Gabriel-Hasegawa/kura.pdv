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
})();

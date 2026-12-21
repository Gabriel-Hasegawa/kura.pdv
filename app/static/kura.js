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
})();

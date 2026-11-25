/* Demonstração do AMP//MIX no navegador: imita o app (window.pywebview.api) com dados de exemplo.
   Mesma interface do programa, sem tocar em nenhum dispositivo de áudio. */
(() => {
  "use strict";
  const limite = (v, a, b) => Math.min(b, Math.max(a, v));
  const inicio = performance.now();
  // ?foto: para as imagens do site (sinal parado num momento de fala, sem transicoes no meio do caminho)
  const FOTO = /foto/.test(location.search);
  const agora = () => FOTO ? 1.181 : (performance.now() - inicio) / 1000;
  if (FOTO) document.write("<style>*,*::before,*::after{transition:none!important}" +
    ".card,.forca{animation:none!important;opacity:1!important;transform:none!important}</style>");
  // #aba ou #aba@rolagem (usado nas fotos do site)
  const [aba, rolagem] = (location.hash || "#mic").slice(1).split("@");
  if (rolagem) addEventListener("load", () => setTimeout(() => {
    const el = document.querySelector("#aba-" + aba); if (el) el.scrollTop = +rolagem;
  }, 900));
  const ATALHOS = { mudo: "Ctrl+Alt+M", proxima_saida: "Ctrl+Alt+S", ganho_mais: "Ctrl+Alt+Up", ganho_menos: "Ctrl+Alt+Down", transmitir: "", parar_sons: "" };
  const SAIDAS = [
    { id: "fone", nome: "Fone de ouvido (Headset)" },
    { id: "tv", nome: "TV da sala (HDMI)" },
    { id: "caixa", nome: "Caixas de som" },
    { id: "monitor", nome: "Monitor (DisplayPort)" },
  ];
  const S = {
    rev: 1, versao: "3.1", msg: 'transmitindo: use "CABLE Output" como microfone nos apps', erro: false,
    tema: { fundo: "#0c0a15", painel: "#151324", campo: "#1f1733", borda: "#3e2466", neon: "#9d4dff", sec: "#00f0ff", texto: "#e8eefa", fraco: "#7675a5" },
    aba: ["mic", "mixer", "sons", "ajustes"].includes(aba) ? aba : "mic",
    so_ativos: false, ver_ocultos: false, voicemeeter: false,
    mic: {
      rodando: true, quer: true, mudo: false, limitador: true, ganho: 12, ganho_max: 40,
      ia: true, ia_ok: true, gate: false, gate_db: -45, comp: true, corte: true, eq: [0, 2, 3], retorno: false,
      entradas: ["Microfone (USB Microphone)", "Microfone do Headset", "CABLE Output (VB-Audio Virtual Cable)"],
      saidas: ["CABLE Input (VB-Audio Virtual Cable)", "Fone de ouvido (Headset)", "TV da sala (HDMI)"],
      entrada: "Microfone (USB Microphone)", saida: "CABLE Input (VB-Audio Virtual Cable)", cabo: true, padrao: false,
    },
    pc: {
      saidas: SAIDAS.map(s => ({ ...s })),
      todas: SAIDAS.map(s => ({ id: s.id, original: s.nome, apelido: "", oculto: false })),
      atual: "fone", mestre: { vol: 0.72, mudo: false },
    },
    nivelador: { ligado: true, limite_db: -12 },
    perfis: ["Jogo", "Filme", "Call"],
    destinos: SAIDAS.map(s => ({ ...s })).concat([{ id: "cabo", nome: "Microfone virtual (amigos ouvem)" }]),
    duplicar: true,
    faixas: [
      { chave: "discord.exe", nome: "Discord", vol: 0.85, mudo: false, ativo: true, sistema: false, oculto: false, roteavel: true, destino: "", copia: "", copiando: false },
      { chave: "spotify.exe", nome: "Spotify", vol: 0.45, mudo: false, ativo: true, sistema: false, oculto: false, roteavel: true, destino: "tv", copia: "", copiando: false },
      { chave: "jogo.exe", nome: "Jogo", vol: 1.0, mudo: false, ativo: true, sistema: false, oculto: false, roteavel: true, destino: "", copia: "", copiando: false },
      { chave: "navegador.exe", nome: "Navegador", vol: 0.6, mudo: false, ativo: false, sistema: false, oculto: false, roteavel: true, destino: "", copia: "", copiando: false },
      { chave: "obs.exe", nome: "OBS Studio", vol: 1.0, mudo: true, ativo: false, sistema: false, oculto: false, roteavel: true, destino: "", copia: "", copiando: false },
      { chave: "~sistema", nome: "Sons do sistema", vol: 0.5, mudo: false, ativo: false, sistema: true, oculto: false, roteavel: false, destino: "", copia: "", copiando: false },
    ],
    sons: ["Buzina", "Aplausos", "Risada", "Rimshot", "Sirene", "Vitória!"].map((nome, k) =>
      ({ id: "s" + k, nome, vol: 0.8, atalho: k < 3 ? `Ctrl+Alt+${k + 1}` : "", existe: true })),
    atalhos: { ...ATALHOS }, atalhos_falhos: [], atalhos_efetivos: { ...ATALHOS },
    inicio: true, icone_visivel: true,
    atualizacao: { nova: "", pronta: false, status: "", erro: false, auto: true, empacotado: true, pagina: "https://github.com/Dollyeee/amp-mix/releases/latest" },
  };
  let teste = null, sons = 0;
  const mudou = (msg) => { S.rev++; if (msg !== undefined) { S.msg = msg; S.erro = false; } };
  const faixa = chave => S.faixas.find(f => f.chave === chave);
  const nomeSaida = id => (S.destinos.find(d => d.id === id) || {}).nome || "padrão do Windows";
  const ok = msg => Promise.resolve({ ok: true, msg: msg || "" });

  // ---------- sinais de exemplo ----------
  function voz(t){  // envelope de fala: sílabas ~4 por segundo, com pausas entre as frases
    const silaba = Math.pow(Math.max(0, Math.sin(t * 2 * Math.PI * 3.6)), 0.7);
    const frase = Math.sin(t * 0.8) + 0.6 * Math.sin(t * 0.31 + 1.3) > -0.35 ? 1 : 0.04;
    return 0.015 + 0.55 * silaba * frase;
  }
  function onda(t, amp, n = 150){
    const out = [];
    for (let i = 0; i < n; i++){
      const x = i / n;
      out.push(amp * (0.62 * Math.sin(2 * Math.PI * (9 * x + t * 6)) + 0.28 * Math.sin(2 * Math.PI * (23 * x - t * 9)) + 0.1 * Math.sin(2 * Math.PI * (57 * x + t * 13))));
    }
    return out;
  }
  function espectro(t, env){
    const out = [];
    for (let b = 0; b < 40; b++){
      const forma = Math.exp(-Math.pow((b - 13) / 9, 2)) * 0.9 + Math.exp(-Math.pow((b - 25) / 5, 2)) * 0.35;
      out.push(limite(forma * (0.35 + env * 1.2) + 0.06 * Math.sin(t * 7 + b * 1.7), 0, 1));
    }
    return out;
  }

  const api = {
    estado: () => Promise.resolve(JSON.parse(JSON.stringify(S))),
    icones: () => Promise.resolve({}),
    quadro: (abaAtual) => {
      const t = agora(), m = S.mic;
      const env = m.rodando && !m.mudo ? voz(t) : 0;
      const ganho = Math.pow(10, m.ganho / 20);
      const saida = Math.min(0.89, env * ganho / 4);
      const q = { rev: S.rev, oculto: false, rodando: m.rodando, limitando: saida > 0.85, sons };
      if (abaAtual === "mixer" || abaAtual === "mini"){
        const musica = 0.32 + 0.12 * Math.abs(Math.sin(t * 2 * Math.PI * 2)) + 0.05 * Math.sin(t * 13);
        q.picos = { "discord.exe": voz(t + 2.1) * 0.8, "spotify.exe": musica, "jogo.exe": 0.25 + 0.25 * Math.pow(Math.abs(Math.sin(t * 1.7)), 6) + 0.05 * Math.sin(t * 31), "~mestre": Math.max(musica, 0.4) };
        if (S.nivelador.ligado && q.picos["jogo.exe"] > 0.4) q.red = { "jogo.exe": 4 };
        return Promise.resolve(q);
      }
      if (abaAtual !== "mic") return Promise.resolve(q);
      q.pe = env / 4; q.ps = saida; q.gr = saida > 0.85 ? 1.5 : 0;
      q.gate = env > 0.05; q.comp = m.comp ? 3 + 4 * env : 0; q.voz = m.ia ? (env > 0.1 ? 0.95 : 0.08) : null;
      if (teste){
        const e = t - teste;
        q.teste = e < 5 ? ["gravando", e / 5] : e < 10 ? ["ouvindo", (e - 5) / 5] : ["", 0];
        if (e >= 10) teste = null;
      } else q.teste = ["", 0];
      if (m.rodando){
        q.oe = onda(t, env / 4 * 3); q.os = onda(t, saida * 1.05); q.fft = espectro(t, env);
      }
      return Promise.resolve(q);
    },
    c: (acao, args = []) => {
      const [a, b, c] = args, m = S.mic;
      switch (acao){
        case "ganho": m.ganho = limite(Math.round(a * 2) / 2, 0, 40); mudou(); return ok();
        case "alternar_mic": m.rodando = !m.rodando; m.quer = m.rodando; mudou(m.rodando ? 'transmitindo: use "CABLE Output" como microfone nos apps' : "transmissão parada"); return ok(S.msg);
        case "alternar_mudo": m.mudo = !m.mudo; mudou(); return ok();
        case "alternar_limitador": m.limitador = !m.limitador; mudou(); return ok();
        case "voz":
          if (["ia", "gate", "comp", "corte"].includes(a)) m[a] = !!b;
          else if (a === "gate_db") m.gate_db = b;
          else if (/^eq\d$/.test(a)) m.eq[+a[2]] = b;
          else if (a === "eq_zerar") m.eq = [0, 0, 0];
          mudou(); return ok();
        case "retorno": m.retorno = !m.retorno; mudou(); return ok(m.retorno ? "retorno ligado: você está se ouvindo" : "retorno desligado");
        case "teste_voz": teste = agora(); return ok("gravando 5 segundos: fale normalmente. Depois toca de volta só no seu fone");
        case "escolher": if (a === "entrada") m.entrada = b; else m.saida = b; mudou(); return ok();
        case "recarregar": mudou("dispositivos atualizados"); return ok(S.msg);
        case "mic_padrao": m.padrao = !m.padrao; mudou(); return ok(m.padrao ? "microfone virtual agora é o padrão do Windows" : "microfone padrão do Windows voltou ao anterior");
        case "saida_pc": S.pc.atual = a; mudou("som do PC agora sai em: " + nomeSaida(a)); return ok(S.msg);
        case "disp": {
          const d = S.pc.todas.find(x => x.id === a); if (!d) return ok();
          if (b === "nome") d.apelido = String(c || "").slice(0, 40); else d.oculto = !!c;
          S.pc.saidas = S.pc.todas.filter(x => !x.oculto || x.id === S.pc.atual).map(x => ({ id: x.id, nome: x.apelido || x.original }));
          mudou(); return ok();
        }
        case "mestre": if (a === "vol") S.pc.mestre.vol = b; else S.pc.mestre.mudo = !S.pc.mestre.mudo; mudou(); return ok();
        case "faixa_volume": { const f = faixa(a); if (f) f.vol = b; return ok(); }
        case "faixa_mudo": { const f = faixa(a); if (f) f.mudo = !f.mudo; mudou(); return ok(); }
        case "faixa_destino": { const f = faixa(a); if (f) f.destino = b || ""; mudou(`${f.nome} agora sai em: ${nomeSaida(b)}`); return ok(S.msg); }
        case "faixa_ocultar": { const f = faixa(a); if (f) f.oculto = !!b; mudou(); return ok(); }
        case "faixa_duplicar": { const f = faixa(a); if (f){ f.copia = b || ""; f.copiando = !!b; } mudou(); return ok(b ? `${f.nome} também sai em: ${nomeSaida(b)}` : "cópia para a segunda saída desligada"); }
        case "nivelador": if (a === "ligado") S.nivelador.ligado = !!b; else S.nivelador.limite_db = b; mudou(); return ok(a === "ligado" ? (b ? "teto de volume ligado: quem passar do limite é abaixado na hora" : "teto de volume desligado") : "");
        case "perfil":
          if (a === "salvar"){ const nome = String(b || "").trim(); if (nome && !S.perfis.includes(nome)) S.perfis.push(nome); mudou(); return ok(`perfil "${nome}" salvo`); }
          if (a === "apagar"){ const nome = S.perfis[b]; S.perfis.splice(b, 1); mudou(); return ok(`perfil "${nome}" apagado`); }
          return ok(`perfil "${S.perfis[b]}" aplicado`);
        case "som_tocar": sons = 1; setTimeout(() => { sons = 0; }, 1200); return ok(m.rodando ? "" : "inicie a transmissão para tocar efeitos no microfone");
        case "som_parar": sons = 0; return ok();
        case "som_editar": {
          const s = S.sons.find(x => x.id === a); if (!s) return ok();
          if (b === "remover") S.sons = S.sons.filter(x => x !== s); else if (b === "nome") s.nome = c; else if (b === "vol") s.vol = c; else if (b === "atalho") s.atalho = c;
          mudou(); return ok();
        }
        case "atalho": S.atalhos[a] = b; S.atalhos_efetivos[a] = b; mudou(); return ok();
        case "inicio": S.inicio = !!a; mudou(); return ok(a ? "o app vai abrir junto com o Windows, na bandeja" : "o app não abre mais com o Windows");
        case "icone_visivel": S.icone_visivel = !!a; mudou(); return ok();
        case "opcao": if (a === "auto_atualizar") S.atualizacao.auto = !!b; else S[a] = b; mudou(); return ok();
        default: return ok();
      }
    },
    escolher_sons: () => Promise.resolve({ ok: false, msg: "na demonstração não dá para escolher arquivos de áudio" }),
    procurar_atualizacao: () => { S.atualizacao.status = "você já está na versão mais recente (3.1)"; mudou(); return ok(S.atualizacao.status); },
    reiniciar_para_atualizar: () => ok(),
    mini_fechar: () => ok(),
    abrir_principal: () => ok(),
  };
  window.pywebview = { api };
})();

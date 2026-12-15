import { emptyGuide, organizeFramework, type ReadingGuide } from './reading-guide.ts';

// Hand-authored against the exact local PDF (arXiv v7, 15 pages). Never selected by title.
const ATTENTION_SHA = 'bdfaa68d8984f0dc02beaca527b76f207d99b666d31d1da728ee0728182df697';

function baseGuide(sha: string, pageCount: number): ReadingGuide {
  if (sha !== ATTENTION_SHA || pageCount !== 15) return emptyGuide(sha);
  return {
    version: 1,
    sourceSha256: sha,
    example: true,
    framework: {
      problem: '如何在序列转换任务中，兼顾翻译质量与训练时的并行计算？',
      gap: '循环网络沿序列位置依次计算，限制了同一训练样本内的并行性。',
      approach:
        '使用以注意力为核心的编码器–解码器；用位置编码表达顺序，并保留前馈网络、残差连接与归一化。',
      contribution:
        '提出 Transformer，并在 WMT 2014 翻译任务中报告较好的 BLEU 与训练成本。结论需要结合任务和配置阅读。',
    },
    recall: '',
    claims: [
      {
        id: 'architecture',
        title: '用注意力组织模型',
        statement: 'Transformer 使用注意力替代序列对齐的循环与卷积层，构建编码器–解码器。',
        source: { page: 2 },
        detail:
          '先沿图 1 追踪输入到输出，再看式 (1) 的计算：Q 与 K 的点积表示匹配程度，缩放并经过 softmax 后，作为 V 的加权系数。多头注意力对不同投影分别执行这个过程。',
        formula: 'Attention(Q, K, V) = softmax(QKᵀ / √dₖ)V',
        question: 'Q、K、V 分别来自哪里？解码器的掩码阻止了什么信息？',
        reflection: '',
        relations: [
          {
            id: 'architecture-figure',
            kind: 'illustrates',
            title: '图 1 · 模型结构',
            explanation:
              '展示编码器、解码器和注意力模块的位置。架构图解释方法的组成；性能证据需要另看实验。',
            source: { page: 3 },
            origin: 'demo',
          },
          {
            id: 'architecture-equation',
            kind: 'defines',
            title: '式 (1) · 缩放点积注意力',
            explanation:
              '定义注意力模块的计算，并在图 2 中展示计算流程。这里的公式定义一个组成部分。',
            source: { page: 4 },
            origin: 'demo',
          },
          {
            id: 'architecture-citation',
            kind: 'context',
            title: '引用 [2] · Bahdanau 等',
            explanation:
              '引言用它交代已有的注意力与翻译研究。此处记录本文的引用用途；未独立核验被引论文。',
            source: { page: 2 },
            origin: 'demo',
          },
        ],
      },
      {
        id: 'parallelism',
        title: '减少位置间的顺序计算',
        statement: '表 1 的逐层比较中，自注意力比循环层需要更少的顺序操作。',
        source: { page: 6 },
        detail:
          '区分三个量：总计算复杂度、必须依次执行的操作数、远距离位置间的路径长度。O(1) 的顺序操作数不表示总计算量是常数；自回归生成仍需逐步产生输出。',
        formula: 'Self-attention: O(n²d) computation; O(1) sequential operations per layer',
        question: '为什么顺序操作数是 O(1)，总计算量却随序列长度平方增长？',
        reflection: '',
        relations: [
          {
            id: 'parallel-table',
            kind: 'supports',
            title: '表 1 · 层的复杂度比较',
            explanation: '表中自注意力的顺序操作数为 O(1)，循环层为 O(n)。这是逐层理论比较。',
            source: { page: 6 },
            origin: 'demo',
          },
          {
            id: 'parallel-scope',
            kind: 'limits',
            title: '§4 · 序列长度的条件',
            explanation:
              '文中讨论 n 小于表示维度 d 时的计算优势。全局自注意力的计算复杂度仍含 n²。',
            source: { page: 7 },
            origin: 'demo',
          },
          {
            id: 'parallel-decoder',
            kind: 'limits',
            title: '§3 · 自回归解码',
            explanation:
              '生成时模型仍使用之前生成的输出。训练时的位置并行性不等于生成整个序列时完全并行。',
            source: { page: 2 },
            origin: 'demo',
          },
        ],
      },
      {
        id: 'translation',
        title: '在翻译任务中检验结果',
        statement: 'Transformer (big) 在 WMT 2014 英译德 newstest2014 上报告 28.4 BLEU。',
        source: { page: 8 },
        detail:
          '对照表 2 的模型行、语言方向和指标。28.4 对应 big 模型的英译德结果。训练数据、模型配置、检查点平均与解码设置共同界定这次比较；不能只归因于单个注意力公式。',
        formula: 'WMT14 EN–DE · Transformer (big) · 28.4 BLEU',
        question: '这个结果对应哪种配置和测试集？还需要哪些信息才能复现实验？',
        reflection: '',
        relations: [
          {
            id: 'translation-table',
            kind: 'supports',
            title: '表 2 · 翻译质量与成本',
            explanation: 'big 模型一行报告英译德 28.4 BLEU，并列出文献中其他模型的结果。',
            source: { page: 8 },
            origin: 'demo',
          },
          {
            id: 'translation-setup',
            kind: 'limits',
            title: '§5 · 数据与训练配置',
            explanation:
              '英译德训练使用约 450 万句对，训练机器使用 8 张 P100；这些条件是解释结果的一部分。',
            source: { page: 7 },
            origin: 'demo',
          },
          {
            id: 'translation-baseline',
            kind: 'context',
            title: '引用 [9] · ConvS2S 基线',
            explanation:
              '表 2 将 ConvS2S 列为比较基线。这里只记录当前论文的比较，不代表已复现或独立核验基线。',
            source: { page: 8 },
            origin: 'demo',
          },
        ],
      },
    ],
  };
}

function original(
  page: number,
  kind: 'figure' | 'table' | 'equation' | 'text',
  rect: [number, number, number, number],
  quote?: string,
) {
  return {
    page,
    kind,
    origin: 'demo' as const,
    position: { pageIndex: page - 1, rects: [rect] },
    ...(quote ? { quote } : {}),
  };
}

// Coordinates are hand-checked against the exact local PDF, in PDF points.
const anchors = {
  architecture: original(
    2,
    'text',
    [104, 446, 508, 493],
    'In this work we propose the Transformer, a model architecture eschewing recurrence and instead relying entirely on an attention mechanism to draw global dependencies between input and output. The Transformer allows for significantly more parallelization and can reach a new state of the art in translation quality after being trained for as little as twelve hours on eight P100 GPUs.',
  ),
  gap: original(
    2,
    'text',
    [104, 543, 508, 637],
    'Recurrent models typically factor computation along the symbol positions of the input and output sequences. Aligning the positions to steps in computation time, they generate a sequence of hidden states h t , as a function of the previous hidden state h t − 1 and the input for position t . This inherently sequential nature precludes parallelization within training examples, which becomes critical at longer sequence lengths, as memory constraints limit batching across examples. Recent work has achieved significant improvements in computational efficiency through factorization tricks [21] and conditional computation [32], while also improving model performance in case of the latter. The fundamental constraint of sequential computation, however, remains.',
  ),
  'architecture-figure': original(3, 'figure', [175, 374, 440, 725]),
  'architecture-equation': original(4, 'equation', [210, 294, 506, 334]),
  'architecture-citation': original(
    2,
    'text',
    [104, 496, 508, 543],
    'Attention mechanisms have become an integral part of compelling sequence modeling and transduc- tion models in various tasks, allowing modeling of dependencies without regard to their distance in the input or output sequences [2, 19]. In all but a few cases [27], however, such attention mechanisms are used in conjunction with a recurrent network.',
  ),
  parallelism: original(6, 'table', [104, 603, 507, 727]),
  'parallel-table': original(6, 'table', [104, 603, 507, 727]),
  'parallel-scope': original(
    7,
    'text',
    [104, 649, 508, 722],
    'length n is smaller than the representation dimensionality d , which is most often the case with sentence representations used by state-of-the-art models in machine translations, such as word-piece [38] and byte-pair [31] representations. To improve computational performance for tasks involving very long sequences, self-attention could be restricted to considering only a neighborhood of size r in the input sequence centered around the respective output position. This would increase the maximum path length to O ( n/r ) . We plan to investigate this approach further in future work.',
  ),
  'parallel-decoder': original(
    2,
    'text',
    [104, 66, 508, 128],
    'Most competitive neural sequence transduction models have an encoder-decoder structure [5, 2, 35]. Here, the encoder maps an input sequence of symbol representations ( x 1 ,...,x n ) to a sequence of continuous representations z = ( z 1 ,...,z n ) . Given z , the decoder then generates an output sequence ( y 1 ,...,y m ) of symbols one element at a time. At each step the model is auto-regressive [10], consuming the previously generated symbols as additional input when generating the next.',
  ),
  translation: original(
    8,
    'text',
    [104, 305, 508, 378],
    'On the WMT 2014 English-to-German translation task, the big transformer model (Transformer (big) in Table 2) outperforms the best previously reported models (including ensembles) by more than 2 . 0 BLEU, establishing a new state-of-the-art BLEU score of 28 . 4 . The configuration of this model is listed in the bottom line of Table 3. Training took 3 . 5 days on 8 P100 GPUs. Even our base model surpasses all previously published models and ensembles, at a fraction of the training cost of any of the competitive models.',
  ),
  'translation-table': original(8, 'table', [104, 542, 507, 727]),
  'translation-setup': original(
    7,
    'text',
    [104, 250, 508, 439],
    '5.1 Training Data and Batching We trained on the standard WMT 2014 English-German dataset consisting of about 4.5 million sentence pairs. Sentences were encoded using byte-pair encoding [ 3], which has a shared source- target vocabulary of about 37000 tokens. For English-French, we used the significantly larger WMT 2014 English-French dataset consisting of 36M sentences and split tokens into a 32000 word-piece vocabulary [38]. Sentence pairs were batched together by approximate sequence length. Each training batch contained a set of sentence pairs containing approximately 25000 source tokens and 25000 target tokens. 5.2 Hardware and Schedule We trained our models on one machine with 8 NVIDIA P100 GPUs. For our base models using the hyperparameters described throughout the paper, each training step took about 0.4 seconds. We trained the base models for a total of 100,000 steps or 12 hours. For our big models,(described on the bottom line of table 3), step time was 1.0 seconds. The big models were trained for 300,000 steps (3.5 days).',
  ),
  'translation-baseline': original(8, 'table', [104, 542, 507, 727]),
  'model-variations': original(
    9,
    'text',
    [104, 247, 508, 380],
    'We further observe in rows (C) and (D) that, as expected, bigger models are better, and dropout is very helpful in avoiding over-fitting.',
  ),
};

function exampleTemplate(sha: string, pageCount: number): ReadingGuide {
  const guide = baseGuide(sha, pageCount);
  if (!guide.example) return guide;
  guide.frameworkChecks = {
    premises: {
      text: '§4 的计算量比较有条件：序列长度 n 小于表示维度 d。表 1 的比较单位是单层，先核对这些定义和适用条件。',
      attribution: 'paper',
    },
    boundaries: {
      text: '表 1 中自注意力仍有 O(n²d) 的计算量；逐层顺序操作为 O(1)，不能推出任意长度都更省计算，也不能推出生成整个序列完全并行。后一个推论还要对照 §3 的自回归解码。',
      attribution: 'inference',
    },
    alternatives: {
      text: '翻译质量的提高，有多少来自注意力结构，有多少来自模型规模、训练设置或正则化？表 3 已做部分变体实验；先核对它控制了什么，再判断哪些替代解释仍未排除。',
      attribution: 'question',
    },
    tests: {
      text: '可以怎样检验效率的适用边界？在相同数据、参数预算、硬件和解码设置下改变序列长度，比较吞吐、显存与质量；若优势只在部分范围出现，就应收窄结论。这是读者提出的检验方案，尚未执行。',
      attribution: 'question',
    },
  };
  guide.frameworkComparisons = [
    {
      id: 'sequential-operations',
      dimension: '每层顺序操作',
      baseline: '循环层：O(n)',
      proposal: '自注意力层：O(1)',
      conditions:
        '按表 1 比较同一序列转换层，n 为序列长度。这里统计必须依次执行的操作数，不能直接当作总计算量或实测延迟。',
      judgement: '该维度支持减少位置间的顺序依赖。自回归生成的整体耗时仍需单独检查。',
      attribution: 'inference',
    },
    {
      id: 'layer-complexity',
      dimension: '每层计算复杂度',
      baseline: '循环层：O(n·d²)',
      proposal: '自注意力层：O(n²·d)',
      conditions:
        '在相同 n、d 下比较复杂度阶数。§4 讨论 n < d 时的计算优势；实际速度还取决于实现与硬件。',
      judgement:
        '优势有条件。n 增大会改变两种复杂度的相对关系；减少顺序步骤不等于在所有长度下降低总计算量。',
      attribution: 'inference',
    },
    {
      id: 'translation-quality',
      dimension: '英译德翻译质量',
      baseline: 'ConvS2S 单模型：25.16 BLEU（表 2）',
      proposal: 'Transformer (big)：28.4 BLEU（表 2）',
      conditions:
        'WMT 2014 EN–DE，newstest2014。表 2 汇总不同工作报告的结果；模型配置与训练条件需要分别核对，不能视为只改变了注意力机制的实验。',
      judgement: '这张表支持本文报告的分数更高；单凭它还不能把差异全部归因于注意力机制。',
      attribution: 'inference',
    },
  ];
  guide.sources = {
    'framework:problem': [anchors.architecture],
    'framework:gap': [anchors.gap],
    'framework:approach': [anchors['architecture-figure']],
    'framework:contribution': [anchors['translation-table']],
    'framework-check:premises': [anchors['parallel-scope']],
    'framework-check:boundaries': [anchors['parallel-table'], anchors['parallel-decoder']],
    'framework-check:alternatives': [anchors['model-variations']],
    'framework-check:tests': [anchors['parallel-scope']],
  };
  for (const row of guide.frameworkComparisons) {
    const table =
      row.id === 'translation-quality' ? anchors['translation-table'] : anchors['parallel-table'];
    for (const field of ['baseline', 'proposal', 'judgement'])
      guide.sources[`framework-compare:${row.id}:${field}`] = [table];
    guide.sources[`framework-compare:${row.id}:conditions`] =
      row.id === 'translation-quality'
        ? [anchors['translation-setup']]
        : row.id === 'layer-complexity'
          ? [anchors['parallel-scope']]
          : [table];
  }
  for (const claim of guide.claims) {
    claim.source = anchors[claim.id as keyof typeof anchors];
    guide.sources[`claim:${claim.id}:statement`] = [claim.source];
    guide.sources[`claim:${claim.id}:formula`] = [
      claim.id === 'architecture'
        ? anchors['architecture-equation']
        : claim.id === 'parallelism'
          ? anchors['parallel-table']
          : anchors['translation-table'],
    ];
    guide.sources[`claim:${claim.id}:detail`] = [
      claim.id === 'architecture' ? anchors['architecture-figure'] : claim.source,
    ];
    for (const relation of claim.relations)
      relation.source = anchors[relation.id as keyof typeof anchors];
  }
  return guide;
}

function organizeExample(guide: ReadingGuide, original: ReadingGuide): ReadingGuide {
  const targets: Record<string, string> = {
    premises: 'parallelism',
    boundaries: 'parallelism',
    tests: 'parallelism',
    alternatives: 'translation',
  };
  const checks = Object.fromEntries(
    Object.entries(targets).filter(([key]) => {
      const field = key as keyof NonNullable<ReadingGuide['frameworkChecks']>;
      return (
        JSON.stringify(guide.frameworkChecks?.[field]) ===
        JSON.stringify(original.frameworkChecks?.[field])
      );
    }),
  );
  const comparisons = Object.fromEntries(
    (guide.frameworkComparisons || [])
      .filter(
        (row) =>
          JSON.stringify(row) ===
          JSON.stringify(original.frameworkComparisons?.find((item) => item.id === row.id)),
      )
      .map((row) => [row.id, row.id === 'translation-quality' ? 'translation' : 'parallelism']),
  );
  return organizeFramework(guide, checks, comparisons);
}

export function initialGuide(sha: string, pageCount: number): ReadingGuide {
  const guide = exampleTemplate(sha, pageCount);
  return guide.example ? organizeExample(guide, guide) : organizeFramework(guide);
}

// Enrich legacy demo anchors only when the corresponding content is still untouched.
export function enrichExampleSources(saved: ReadingGuide, pageCount: number): ReadingGuide {
  if (!saved.example || saved.sourceSha256 !== ATTENTION_SHA || pageCount !== 15)
    return organizeFramework(saved);
  const original = exampleTemplate(saved.sourceSha256, pageCount);
  const next = structuredClone(saved);
  next.sources ||= {};
  // Add new reading perspectives to old examples once; explicit empty edits remain empty.
  if (!Object.hasOwn(next, 'frameworkChecks')) {
    next.frameworkChecks = structuredClone(original.frameworkChecks);
    for (const [key, sources] of Object.entries(original.sources!)) {
      if (key.startsWith('framework-check:') && !Object.hasOwn(next.sources, key))
        next.sources[key] = structuredClone(sources);
    }
  }
  if (!Object.hasOwn(next, 'frameworkComparisons')) {
    next.frameworkComparisons = structuredClone(original.frameworkComparisons);
    for (const [key, sources] of Object.entries(original.sources!)) {
      if (key.startsWith('framework-compare:') && !Object.hasOwn(next.sources, key))
        next.sources[key] = structuredClone(sources);
    }
  }
  for (const field of ['problem', 'gap', 'approach', 'contribution'] as const) {
    const key = `framework:${field}`;
    if (!Object.hasOwn(next.sources, key) && next.framework[field] === original.framework[field])
      next.sources[key] = original.sources![key];
  }
  for (const claim of next.claims) {
    const example = original.claims.find((item) => item.id === claim.id);
    if (!example) continue;
    for (const field of ['statement', 'formula', 'detail'] as const) {
      const key = `claim:${claim.id}:${field}`;
      if (!Object.hasOwn(next.sources, key) && claim[field] === example[field]) {
        next.sources[key] = original.sources![key];
        if (field === 'statement' && !claim.source.position) claim.source = example.source;
      }
    }
    for (const relation of claim.relations) {
      const source = example.relations.find((item) => item.id === relation.id);
      if (
        source &&
        relation.origin === 'demo' &&
        !relation.source.position &&
        !Object.hasOwn(next.sources, `relation:${claim.id}:${relation.id}`)
      )
        relation.source = source.source;
    }
  }
  return organizeExample(next, original);
}

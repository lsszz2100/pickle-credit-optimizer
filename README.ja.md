[English](README.md) · [한국어](README.ko.md) · [中文](README.zh.md) · **日本語**

# ⚡ Pickle ルーチンのクレジット節約診断

[![GitHub stars](https://img.shields.io/github/stars/lsszz2100/pickle-credit-optimizer?style=social)](https://github.com/lsszz2100/pickle-credit-optimizer/stargazers)

ローカルのルーチン名、実行間隔、履歴をもとに、最適化前後の消費量を見積もる韓国語 UI のミニアプリです。

- 過去 30 日間に無料の事前チェックで AI 呼び出しを省けた回数を確認できます。
- 24 時間の実行分布から、ルーチンが集中する時間帯を探せます。
- ライブモードと手入力モードで、ルーチンの健康スコア（100 点満点）、ランク（S～D）、5 項目のうち達成率が最も低い項目の改善案を確認できます。
- 相対単位で 1 日の消費量を計算し、クレジットが何倍長持ちするかを試算できます。
- 現状維持、おすすめのルーチン、高コスト優先、すべての最適化の 4 通りを比較できます。
- ローカルの診断結果を Markdown の要約、CSV の一覧、JSON データで保存できます。
- ローカルのルーチンを読み込めない場合は、手入力で試算できます。
- [3 ステップのインストール手順](README.md#-install-in-three-lines)に沿って Pickle に追加できます。
- Pickle をはじめて使う方は[こちらの招待リンク](https://pickle.com/i/DTPK7SW3)（招待コード `DTPK7SW3`）から。招待が完了すると双方に 1 日分の利用量リセットチケットが 1 枚ずつ付与されます（韓国・アメリカ・日本・香港・シンガポール・トルコで利用可能）。
- [ソースコード](https://github.com/lsszz2100/pickle-credit-optimizer)は [MIT ライセンス](LICENSE)で公開しています。

## テスト

`python3 -m unittest discover -s tests` でランクの境界値、不正な入力、Markdown・JSON レポートを検証します。Node.js があれば Python と手入力モードの計算結果も比較します。

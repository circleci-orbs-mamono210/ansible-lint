# epel の設定原本と過去の記録

3.0.0 では通常の注入用 pack から [epel の6ジョブ用 ZIP](../short-name/README.md) を生成する。
`pack.py` は設定原本の commit、SHA-256 と旧記録の再現に使う置換関数だけを提供する。
`verify.py` の CircleCI 読み取り、ページ送り、対象の一意性と成否の検査は現在も共用する。

## 2.1.0 の検証記録（#5585）

専用ブランチ `5585` の `pack-role-handoff` と、観測処理を挿入した別の pack の生成は廃止した。
[当時の実行手順](https://github.com/circleci-orbs-mamono210/ansible-lint/blob/111101f9cf9b8df0dc9c4e556a68abac115d4839/.circleci/role-handoff/README.md)
は v2.1.0 に限って参照する。

`observe.py` と `verify.py` の旧記録の照合は、コマンドの候補取り違え、環境変数の空文字、
記録欠落、ジョブ重複や失敗を検出する回帰試験に使用する。
リポジトリのルートで `python3 -B .circleci/role-handoff/test_verify.py` を実行できる。
3.0.0 の `omitted-pack` でもこの試験を実行する。旧版の観測記録は v3 の判定対象外とする。

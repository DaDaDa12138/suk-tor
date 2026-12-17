#!/usr/bin/env bash
# 远端生产升级：显式拉 tag → retag latest → 重建容器 → 等健康检查。
# 失败时只允许自动回滚到最低安全版本（默认 v2026-12-17c），且回滚前必须把待自动发送
# 的授权候补改成 blocked；低于最低安全版本则禁止回滚，直接停止服务等待人工复核。
# 用法：scripts/upgrade.sh TAG
#       HOST=root@1.2.3.4 SSH_PORT=22 scripts/upgrade.sh 2026-11-24a
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE=${IMAGE:-nick404/suk}
TAG=${1:-}
HOST=${HOST:?请设置 HOST=user@server}
SSH_PORT=${SSH_PORT:-22}
HEALTH_TIMEOUT=${HEALTH_TIMEOUT:-90}
MIN_SAFE_TAG=${MIN_SAFE_TAG:-2026-12-17c}
SUK_DIR=${SUK_DIR:-/opt/suk}
GATE_B64='IyEvdXNyL2Jpbi9lbnYgcHl0aG9uMwoiIiLlm57mu5rlronlhajpl7jvvJrlnKjmioogU3VrLVRvciDpmY3nuqfliLDml6fplZzlg4/kuYvliY3mo4Dmn6Uv5pS25bC+44CCCgrnlKjms5XvvIjlnKjlrr/kuLvmnLrnlKjnm67moIfplZzlg4/ph4znmoQgcHl0aG9uIOaJp+ihjO+8jOWPquaJk+W8gCBTUUxpdGXvvIzkuI3lkK/liqjlupTnlKjvvInvvJoKICBweXRob24gcm9sbGJhY2tfZ2F0ZS5weSAtLWRiIC9kYXRhL3N1ay5kYiAtLXRhcmdldCAyMDI2LTEyLTE3ZSAtLW1pbi1zYWZlIDIwMjYtMTItMTdjCgrpgIDlh7rnoIHvvJoKICAwICDlhYHorrjlm57mu5rvvIjoi6Xnm67moIfniYjmnKzkuI3nkIbop6PlvZPliY3mnaXmupAv6K+B5o2u5o6I5p2D5aWR57qm77yM5bey5YWI6Zi75pat5omA5pyJ5b6F6Ieq5Yqo5Y+R6YCB5o6I5p2D77yJCiAgMyAg56aB5q2i5Zue5rua77yI55uu5qCH54mI5pys5L2O5LqO5pyA5L2O5a6J5YWo54mI5pys44CB5Yir5ZCNL+mdnuinhOiMg+eJiOacrOOAgeaIluaVsOaNruW6k+eKtuaAgeaXoOazleehruiupO+8iQogIDIgIOWPguaVsC/nlKjms5XplJnor68KCuS4peagvOeJiOacrOinhOWIme+8muWPquaOpeWPl+inhOiMgyBEb2NrZXIgdGFnIGBZWVlZLU1NLUREPOWwj+WGmeWtl+avjT5g77yb5ouS57udIGxhdGVzdC9tYWlu44CBCuW4piB2IOWJjee8gOeahOWIq+WQjeOAgeaXoOWQjue8gOaXpeacn+OAgeWkp+WGmeWtl+avjeaIluWFtuWug+mdnuinhOiMgyB0YWfvvIzpgb/lhY3nlKjliKvlkI3nu5Xov4fmr5TovoPjgIIKCuS4uuS7gOS5iOmcgOimgeWug++8mgogIHYyMDI2LTEyLTE3YiDlj4rmm7Tml6nniYjmnKzku43luKYgcUJpdHRvcnJlbnQg5o6n5Yi26IO95Yqb77yM5LiU5rKh5pyJIHBvbGljeV9zdGF0Ze+8mwogIHYyMDI2LTEyLTE3YyDmlLbmlZvkuLrlj6ror7sr5o+Q5Lqk77yM5L2G5LuN5Lya6Ieq5Yqo5Y+R6YCBIHBvbGljeV9zdGF0ZT0nYXV0aG9yaXplZCcg55qE5YCZ6KGl77ybCiAgdjIwMjYtMTItMTdkL2Ug5aKe5Yqg5o6I5p2D5a2X5q6177yM5Y205LuN5LiN55CG6KejIHYxN2Yg55qE5p2l5rqQ57uR5a6a5LiOIGV2aWRlbmNlX3JldiDlpZHnuqbjgIIKICDlm6DmraTlm57mu5rliLDku7vkvZUgPCAyMDI2LTEyLTE3ZiDnmoTnm67moIfliY3vvIzpg73lv4Xpobvmioogd2FpdGluZyDnmoQgYXV0aG9yaXplZCDooYzmlLnkuLoKICBibG9ja2Vk77yM6YG/5YWN5penIHdvcmtlciDkuIDlkK/liqjlsLHlj5HpgIHnlKjmiLfmsqHmnInmjInlvZPliY3lpZHnuqbmmI7noa7mjojmnYPnmoTku7vliqHjgIIKIiIiCmZyb20gX19mdXR1cmVfXyBpbXBvcnQgYW5ub3RhdGlvbnMKCmltcG9ydCBhcmdwYXJzZQppbXBvcnQgZGF0ZXRpbWUgYXMgX2R0CmltcG9ydCBqc29uCmltcG9ydCByZQppbXBvcnQgc3FsaXRlMwppbXBvcnQgc3lzCgojIENhbm9uaWNhbCBpbWFnZSB0YWcgdXNlZCBieSBzY3JpcHRzL3VwZ3JhZGUuc2g6IGRhdGUgKyBvbmUgbG93ZXJjYXNlIHN1ZmZpeC4KVEFHX1JFID0gcmUuY29tcGlsZShyIl4oWzAtOV17NH0tWzAtOV17Mn0tWzAtOV17Mn0pKFthLXpdKSQiKQojIEZpcnN0IHZlcnNpb24gdGhhdCB1bmRlcnN0YW5kcyBzb3VyY2UtYm91bmQgYXV0aG9yaXphdGlvbiArIGV2aWRlbmNlX3Jldi4KQVVUSF9DT05UUkFDVF9NSU4gPSAiMjAyNi0xMi0xN2YiCiMgRmlyc3QgdmVyc2lvbiB3aXRoIHRoZSBhdXRoX2tpbmQvLi4uIGNvbHVtbnMgKHYxN2QpLgpBVVRIX0NPTFVNTlNfTUlOID0gIjIwMjYtMTItMTdkIgoKCmRlZiBfZW1pdChwYXlsb2FkOiBkaWN0KSAtPiBOb25lOgogICAgcHJpbnQoanNvbi5kdW1wcyhwYXlsb2FkLCBlbnN1cmVfYXNjaWk9RmFsc2UpKQoKCmRlZiBfY2Fub25pY2FsX3RhZyh2YWx1ZTogc3RyKSAtPiBib29sOgogICAgbSA9IFRBR19SRS5tYXRjaCh2YWx1ZSBvciAiIikKICAgIGlmIG5vdCBtOgogICAgICAgIHJldHVybiBGYWxzZQogICAgdHJ5OgogICAgICAgIF9kdC5kYXRlLmZyb21pc29mb3JtYXQobS5ncm91cCgxKSkKICAgIGV4Y2VwdCBWYWx1ZUVycm9yOgogICAgICAgIHJldHVybiBGYWxzZQogICAgcmV0dXJuIFRydWUKCgpkZWYgX3RhYmxlX2V4aXN0cyhjb25uOiBzcWxpdGUzLkNvbm5lY3Rpb24sIG5hbWU6IHN0cikgLT4gYm9vbDoKICAgIHJvdyA9IGNvbm4uZXhlY3V0ZSgKICAgICAgICAiU0VMRUNUIDEgRlJPTSBzcWxpdGVfbWFzdGVyIFdIRVJFIHR5cGU9J3RhYmxlJyBBTkQgbmFtZT0/IiwgKG5hbWUsKQogICAgKS5mZXRjaG9uZSgpCiAgICByZXR1cm4gcm93IGlzIG5vdCBOb25lCgoKZGVmIF9jb2x1bW5zKGNvbm46IHNxbGl0ZTMuQ29ubmVjdGlvbiwgdGFibGU6IHN0cikgLT4gc2V0W3N0cl06CiAgICByZXR1cm4ge3N0cihyWzFdKSBmb3IgciBpbiBjb25uLmV4ZWN1dGUoZiJQUkFHTUEgdGFibGVfaW5mbyh7dGFibGV9KSIpLmZldGNoYWxsKCl9CgoKZGVmIF9zY2hlbWFfcHJvYmxlbShjb25uOiBzcWxpdGUzLkNvbm5lY3Rpb24sIHRhcmdldDogc3RyKSAtPiBkaWN0IHwgTm9uZToKICAgICIiIlJldHVybiBhIGZhaWwtY2xvc2VkIHNjaGVtYSBwcm9ibGVtIGZvciB0aGUgdGFyZ2V0J3MgZXhwZWN0YXRpb25zLgoKICAgIE5ld2VyIGNvbHVtbnMgYXJlIGhhcm1sZXNzIHdoZW4gcm9sbGluZyBiYWNrIHRvIGFuIG9sZGVyIGJpbmFyeTsgd2UgdGhlcmVmb3JlCiAgICBvbmx5IHJlcXVpcmUgd2hhdCB0aGUgVEFSR0VUIHZlcnNpb24gbXVzdCBiZSBhYmxlIHRvIHJlYWQvaW50ZXJwcmV0LiBBIHYxN2UKICAgIGRhdGFiYXNlIGlzIHZhbGlkIGZvciB0YXJnZXQgdjE3ZSwgd2hpbGUgYSB0YXJnZXQgPj0gdjE3ZiBtdXN0IGhhdmUgdGhlIGZ1bGwKICAgIHYxN2YgY29sdW1ucy90YWJsZXMuCiAgICAiIiIKICAgIGlmIG5vdCBfdGFibGVfZXhpc3RzKGNvbm4sICJkZWZlcnJlZF9kb3dubG9hZHMiKToKICAgICAgICByZXR1cm4geyJyZWFzb24iOiAi5pWw5o2u5bqT57y65bCRIGRlZmVycmVkX2Rvd25sb2FkcyDooajvvIzml6Dms5Xnoa7orqTml6fniYjmnKzlkK/liqjlkI7kuI3kvJroh6rliqjlj5HpgIHvvJvlgZzmraLlubbkurrlt6XlpI3moLjjgIIifQogICAgY29scyA9IF9jb2x1bW5zKGNvbm4sICJkZWZlcnJlZF9kb3dubG9hZHMiKQogICAgY29yZSA9IHsic3RhdHVzIiwgInBvbGljeV9zdGF0ZSIsICJwb2xpY3lfcmVhc29uIiwgImNsYWltX2F0IiwgImNsYWltX293bmVyIiwgInByaW9yaXR5In0KICAgIGlmIG5vdCBjb3JlLmlzc3Vic2V0KGNvbHMpOgogICAgICAgIHJldHVybiB7CiAgICAgICAgICAgICJyZWFzb24iOiAiZGVmZXJyZWRfZG93bmxvYWRzIOe8uuWwkeWuieWFqOWbnua7muaJgOmcgOWIl++8iHBvbGljeV9zdGF0ZSDnrYnvvInvvIzml6Dms5Xnoa7orqTnirbmgIHvvJvlgZzmraLlubbkurrlt6XlpI3moLjjgIIiLAogICAgICAgICAgICAibWlzc2luZyI6IHNvcnRlZChjb3JlIC0gY29scyksCiAgICAgICAgfQogICAgaWYgdGFyZ2V0ID49IEFVVEhfQ09MVU1OU19NSU46CiAgICAgICAgYXV0aF9jb2xzID0geyJhdXRoX2tpbmQiLCAiYXV0aF9hdCIsICJhdXRoX2hhc2giLCAiYXV0aF9wb2xpY3lfdmVyc2lvbiIsCiAgICAgICAgICAgICAgICAgICAgICJhdXRoX3NhdmVwYXRoIiwgImF1dGhfY2F0ZWdvcnkifQogICAgICAgIGlmIG5vdCBhdXRoX2NvbHMuaXNzdWJzZXQoY29scyk6CiAgICAgICAgICAgIHJldHVybiB7CiAgICAgICAgICAgICAgICAicmVhc29uIjogIuebruagh+eJiOacrOimgeaxguaOiOadg+Wtl+aute+8iGF1dGhfa2luZC9hdXRoX2hhc2gg562J77yJ77yM5pWw5o2u5bqT57y65bCR6L+Z5Lqb5YiX77yb5YGc5q2i5bm25Lq65bel5aSN5qC444CCIiwKICAgICAgICAgICAgICAgICJtaXNzaW5nIjogc29ydGVkKGF1dGhfY29scyAtIGNvbHMpLAogICAgICAgICAgICB9CiAgICBpZiB0YXJnZXQgPj0gQVVUSF9DT05UUkFDVF9NSU46CiAgICAgICAgdjE3Zl9jb2xzID0geyJhdXRoX3NvdXJjZV9pZCIsICJldmlkZW5jZV9yZXYifQogICAgICAgIGlmIG5vdCB2MTdmX2NvbHMuaXNzdWJzZXQoY29scyk6CiAgICAgICAgICAgIHJldHVybiB7CiAgICAgICAgICAgICAgICAicmVhc29uIjogIuebruagh+eJiOacrOimgeaxgiB2MTdmIOadpea6kC/or4Hmja7mjojmnYPlrZfmrrXvvIhhdXRoX3NvdXJjZV9pZC9ldmlkZW5jZV9yZXbvvInvvIzmlbDmja7lupPnvLrlsJHvvJvlgZzmraLlubbkurrlt6XlpI3moLjjgIIiLAogICAgICAgICAgICAgICAgIm1pc3NpbmciOiBzb3J0ZWQodjE3Zl9jb2xzIC0gY29scyksCiAgICAgICAgICAgIH0KICAgICAgICBmb3IgdGFibGUgaW4gKCJkZXRhaWxfcGVuZGluZyIsICJzb3VyY2Vfcm91bmRzIik6CiAgICAgICAgICAgIGlmIG5vdCBfdGFibGVfZXhpc3RzKGNvbm4sIHRhYmxlKToKICAgICAgICAgICAgICAgIHJldHVybiB7InJlYXNvbiI6IGYi55uu5qCH54mI5pys6KaB5rGCIHt0YWJsZX0g6KGo77yM5pWw5o2u5bqT57y65bCR77yb5YGc5q2i5bm25Lq65bel5aSN5qC444CCIiwgIm1pc3NpbmciOiBbdGFibGVdfQogICAgICAgIHNpX2NvbHMgPSBfY29sdW1ucyhjb25uLCAic291cmNlX2l0ZW1zIikKICAgICAgICBpZiAic2l6ZV9jb25mbGljdCIgbm90IGluIHNpX2NvbHM6CiAgICAgICAgICAgIHJldHVybiB7InJlYXNvbiI6ICLnm67moIfniYjmnKzopoHmsYIgc291cmNlX2l0ZW1zLnNpemVfY29uZmxpY3Qg5YiX77yM5pWw5o2u5bqT57y65bCR77yb5YGc5q2i5bm25Lq65bel5aSN5qC444CCIiwKICAgICAgICAgICAgICAgICAgICAibWlzc2luZyI6IFsic291cmNlX2l0ZW1zLnNpemVfY29uZmxpY3QiXX0KICAgICAgICBkc19jb2xzID0gX2NvbHVtbnMoY29ubiwgImRldGFpbF9zdGF0ZSIpCiAgICAgICAgbWlzc2luZyA9IHsiYXR0ZW1wdGVkX3NpZ25hbF9rZXkiLCAiYXR0ZW1wdGVkX3NpZ25hbF9hdCJ9IC0gZHNfY29scwogICAgICAgIGlmIG1pc3Npbmc6CiAgICAgICAgICAgIHJldHVybiB7InJlYXNvbiI6ICLnm67moIfniYjmnKzopoHmsYIgZGV0YWlsX3N0YXRlIOeahOWwneivleS/oeWPt+WIl++8jOaVsOaNruW6k+e8uuWwke+8m+WBnOatouW5tuS6uuW3peWkjeaguOOAgiIsCiAgICAgICAgICAgICAgICAgICAgIm1pc3NpbmciOiBzb3J0ZWQobWlzc2luZyl9CiAgICByZXR1cm4gTm9uZQoKCmRlZiBnYXRlKGRiX3BhdGg6IHN0ciwgdGFyZ2V0OiBzdHIsIG1pbl9zYWZlOiBzdHIpIC0+IGludDoKICAgIGlmIG5vdCBfY2Fub25pY2FsX3RhZyh0YXJnZXQpIG9yIG5vdCBfY2Fub25pY2FsX3RhZyhtaW5fc2FmZSk6CiAgICAgICAgX2VtaXQoeyJvayI6IEZhbHNlLCAiYWN0aW9uIjogImludmFsaWRfdGFnIiwgInRhcmdldCI6IHRhcmdldCwgIm1pbl9zYWZlIjogbWluX3NhZmUsCiAgICAgICAgICAgICAgICJyZWFzb24iOiAi54mI5pys5b+F6aG75piv6KeE6IyDIHRhZyBZWVlZLU1NLUREPOWwj+WGmeWtl+avjT7vvJvmi5Lnu50gbGF0ZXN0L21haW4vdiDliY3nvIDnrYnliKvlkI3jgIIifSkKICAgICAgICByZXR1cm4gMgogICAgaWYgdGFyZ2V0IDwgbWluX3NhZmU6CiAgICAgICAgX2VtaXQoewogICAgICAgICAgICAib2siOiBGYWxzZSwKICAgICAgICAgICAgImFjdGlvbiI6ICJmb3JiaWRfcm9sbGJhY2siLAogICAgICAgICAgICAidGFyZ2V0IjogdGFyZ2V0LAogICAgICAgICAgICAibWluX3NhZmUiOiBtaW5fc2FmZSwKICAgICAgICAgICAgInJlYXNvbiI6ICgKICAgICAgICAgICAgICAgIGYi5Zue5rua55uu5qCHIHt0YXJnZXR9IOS9juS6juacgOS9juWuieWFqOeJiOacrCB7bWluX3NhZmV977ya5pen54mI5pys5LuN5bimIHFCIOaOp+WItuaIluacquWPl+S/neaKpOeahOiHquWKqOWPkemAge+8jCIKICAgICAgICAgICAgICAgICLnpoHmraLoh6rliqjlm57mu5rvvJvor7flgZzmraLmnI3liqHlubbkurrlt6XlpI3moLjjgIIiCiAgICAgICAgICAgICksCiAgICAgICAgfSkKICAgICAgICByZXR1cm4gMwoKICAgIHRyeToKICAgICAgICBjb25uID0gc3FsaXRlMy5jb25uZWN0KGRiX3BhdGgsIHRpbWVvdXQ9MTAuMCkKICAgIGV4Y2VwdCBzcWxpdGUzLkVycm9yIGFzIGV4YzoKICAgICAgICBfZW1pdCh7Im9rIjogRmFsc2UsICJhY3Rpb24iOiAiZGJfdW5hdmFpbGFibGUiLCAidGFyZ2V0IjogdGFyZ2V0LCAiZXJyb3IiOiBzdHIoZXhjKX0pCiAgICAgICAgcmV0dXJuIDMKICAgIHRyeToKICAgICAgICBwcm9ibGVtID0gX3NjaGVtYV9wcm9ibGVtKGNvbm4sIHRhcmdldCkKICAgICAgICBpZiBwcm9ibGVtOgogICAgICAgICAgICBfZW1pdCh7Im9rIjogRmFsc2UsICJhY3Rpb24iOiAic2NoZW1hX3Vua25vd24iLCAidGFyZ2V0IjogdGFyZ2V0LCAqKnByb2JsZW19KQogICAgICAgICAgICByZXR1cm4gMwoKICAgICAgICAjIOaXp+Wlkee6pu+8iDwgdjE3Zu+8ieeahCB3b3JrZXIg5LiN5qCh6aqM5p2l5rqQ57uR5a6aL2V2aWRlbmNlX3Jldu+8m+S7u+S9lSB3YWl0aW5nIOeahAogICAgICAgICMgYXV0aG9yaXplZCDooYzpg73lj6/og73ooqvlroPku6zoh6rliqjlj5HpgIHvvIzlv4XpobvlhYjpmLvmlq3jgIJ2MTdlIOS9nOS4uuebruagh+WQjOagt+mAgueUqOOAggogICAgICAgIG5lZWRzX2Jsb2NrID0gdGFyZ2V0IDwgQVVUSF9DT05UUkFDVF9NSU4gb3IgdGFyZ2V0IDw9IG1pbl9zYWZlCiAgICAgICAgYmxvY2tlZCA9IDAKICAgICAgICBpZiBuZWVkc19ibG9jazoKICAgICAgICAgICAgY3VyID0gY29ubi5leGVjdXRlKAogICAgICAgICAgICAgICAgIlVQREFURSBkZWZlcnJlZF9kb3dubG9hZHMgIgogICAgICAgICAgICAgICAgIlNFVCBwb2xpY3lfc3RhdGU9J2Jsb2NrZWQnLCAiCiAgICAgICAgICAgICAgICAiICAgIHBvbGljeV9yZWFzb249J+Wbnua7muWJjemYu+aWre+8mumcgOS6uuW3peWkjeaguOWQjumHjeaWsOaOiOadgycsICIKICAgICAgICAgICAgICAgICIgICAgcHJpb3JpdHk9MCwgY2xhaW1fYXQ9MCwgY2xhaW1fb3duZXI9TlVMTCAiCiAgICAgICAgICAgICAgICAiV0hFUkUgc3RhdHVzPSd3YWl0aW5nJyBBTkQgcG9saWN5X3N0YXRlPSdhdXRob3JpemVkJyIKICAgICAgICAgICAgKQogICAgICAgICAgICBibG9ja2VkID0gaW50KGN1ci5yb3djb3VudCBvciAwKQogICAgICAgICAgICBjb25uLmNvbW1pdCgpCiAgICAgICAgICAgIHJlbWFpbmluZyA9IGNvbm4uZXhlY3V0ZSgKICAgICAgICAgICAgICAgICJTRUxFQ1QgQ09VTlQoKikgRlJPTSBkZWZlcnJlZF9kb3dubG9hZHMgV0hFUkUgc3RhdHVzPSd3YWl0aW5nJyBBTkQgcG9saWN5X3N0YXRlPSdhdXRob3JpemVkJyIKICAgICAgICAgICAgKS5mZXRjaG9uZSgpWzBdCiAgICAgICAgICAgIGlmIHJlbWFpbmluZzoKICAgICAgICAgICAgICAgIF9lbWl0KHsKICAgICAgICAgICAgICAgICAgICAib2siOiBGYWxzZSwKICAgICAgICAgICAgICAgICAgICAiYWN0aW9uIjogImJsb2NrX2luY29tcGxldGUiLAogICAgICAgICAgICAgICAgICAgICJ0YXJnZXQiOiB0YXJnZXQsCiAgICAgICAgICAgICAgICAgICAgImJsb2NrZWQiOiBibG9ja2VkLAogICAgICAgICAgICAgICAgICAgICJyZW1haW5pbmdfYXV0aG9yaXplZCI6IHJlbWFpbmluZywKICAgICAgICAgICAgICAgIH0pCiAgICAgICAgICAgICAgICByZXR1cm4gMwogICAgICAgICAgICBfZW1pdCh7CiAgICAgICAgICAgICAgICAib2siOiBUcnVlLAogICAgICAgICAgICAgICAgImFjdGlvbiI6ICJibG9ja19wZW5kaW5nX2F1dGhvcml6ZWQiLAogICAgICAgICAgICAgICAgInRhcmdldCI6IHRhcmdldCwKICAgICAgICAgICAgICAgICJtaW5fc2FmZSI6IG1pbl9zYWZlLAogICAgICAgICAgICAgICAgImJsb2NrZWQiOiBibG9ja2VkLAogICAgICAgICAgICAgICAgInJlbWFpbmluZ19hdXRob3JpemVkIjogMCwKICAgICAgICAgICAgfSkKICAgICAgICAgICAgcmV0dXJuIDAKCiAgICAgICAgX2VtaXQoeyJvayI6IFRydWUsICJhY3Rpb24iOiAiYWxsb3ciLCAidGFyZ2V0IjogdGFyZ2V0LCAibWluX3NhZmUiOiBtaW5fc2FmZX0pCiAgICAgICAgcmV0dXJuIDAKICAgIGV4Y2VwdCBzcWxpdGUzLkVycm9yIGFzIGV4YzoKICAgICAgICBfZW1pdCh7Im9rIjogRmFsc2UsICJhY3Rpb24iOiAiZGJfZXJyb3IiLCAidGFyZ2V0IjogdGFyZ2V0LCAiZXJyb3IiOiBzdHIoZXhjKX0pCiAgICAgICAgcmV0dXJuIDMKICAgIGZpbmFsbHk6CiAgICAgICAgY29ubi5jbG9zZSgpCgoKZGVmIG1haW4oYXJndjogbGlzdFtzdHJdIHwgTm9uZSA9IE5vbmUpIC0+IGludDoKICAgIHBhcnNlciA9IGFyZ3BhcnNlLkFyZ3VtZW50UGFyc2VyKGRlc2NyaXB0aW9uPSJTdWstVG9yIOWbnua7muWuieWFqOmXuCIpCiAgICBwYXJzZXIuYWRkX2FyZ3VtZW50KCItLWRiIiwgcmVxdWlyZWQ9VHJ1ZSkKICAgIHBhcnNlci5hZGRfYXJndW1lbnQoIi0tdGFyZ2V0IiwgcmVxdWlyZWQ9VHJ1ZSkKICAgIHBhcnNlci5hZGRfYXJndW1lbnQoIi0tbWluLXNhZmUiLCBkZWZhdWx0PSIyMDI2LTEyLTE3YyIpCiAgICBhcmdzID0gcGFyc2VyLnBhcnNlX2FyZ3MoYXJndikKICAgIHJldHVybiBnYXRlKGFyZ3MuZGIsIGFyZ3MudGFyZ2V0LCBhcmdzLm1pbl9zYWZlKQoKCmlmIF9fbmFtZV9fID09ICJfX21haW5fXyI6CiAgICBzeXMuZXhpdChtYWluKCkpCg=='

[[ -n "$TAG" ]] || { echo "用法：$0 TAG（例如 2026-11-24a）" >&2; exit 2; }
[[ "$TAG" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}[a-z]$ ]] || { echo "非法 tag：$TAG" >&2; exit 2; }
[[ "$MIN_SAFE_TAG" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}[a-z]$ ]] || { echo "非法 MIN_SAFE_TAG：$MIN_SAFE_TAG" >&2; exit 2; }

echo "==> 升级 $HOST → $IMAGE:$TAG（最低安全回滚版本 $MIN_SAFE_TAG）"
ssh -p "$SSH_PORT" -o BatchMode=yes "$HOST" \
  "IMAGE='$IMAGE' TAG='$TAG' HEALTH_TIMEOUT='$HEALTH_TIMEOUT' MIN_SAFE_TAG='$MIN_SAFE_TAG' SUK_DIR='$SUK_DIR' GATE_B64='$GATE_B64' bash -s" <<'REMOTE'
set -euo pipefail
cd "$SUK_DIR"

prev="$(cat .suk-image 2>/dev/null || true)"

stop_service() {
  # 停止容器而不是删除容器/数据；保留现场供人工复核。
  docker compose stop suk >/dev/null 2>&1 || docker stop suk >/dev/null 2>&1 || true
}

run_gate() {
  local target="$1"
  printf '%s' "$GATE_B64" | base64 -d | \
    docker run --rm -i --entrypoint python -v "$SUK_DIR/data:/data" \
      "$IMAGE:$TAG" - --db /data/suk.db --target "$target" --min-safe "$MIN_SAFE_TAG"
}

rollback() {
  if [[ -z "$prev" ]]; then
    echo "!! 没有可回滚的上一版 tag；停止服务等待人工复核" >&2
    stop_service
    return 1
  fi
  stop_service
  echo "==> 回滚安全闸：检查 $prev（worker 已停止）" >&2
  if ! run_gate "$prev"; then
    echo "!! 安全闸拒绝自动回滚到 $prev；已停止服务，等待人工复核（未启动旧版本 worker）" >&2
    stop_service
    return 1
  fi
  echo "==> 回滚到 $prev" >&2
  if ! docker pull "$IMAGE:$prev" >/dev/null; then
    echo "!! 拉取回滚镜像失败；停止服务等待人工复核" >&2
    stop_service
    return 1
  fi
  if ! docker tag "$IMAGE:$prev" "$IMAGE:latest"; then
    stop_service
    return 1
  fi
  if ! docker compose up -d --force-recreate; then
    echo "!! 回滚容器启动失败；停止服务等待人工复核" >&2
    stop_service
    return 1
  fi
  local prev_id
  prev_id="$(docker image inspect "$IMAGE:$prev" --format '{{.Id}}')"
  for _ in $(seq 1 30); do
    local st rid
    st="$(docker inspect -f '{{.State.Health.Status}}' suk 2>/dev/null || echo starting)"
    rid="$(docker inspect -f '{{.Image}}' suk 2>/dev/null || true)"
    if [[ "$st" == healthy && "$rid" == "$prev_id" ]]; then
      echo "$prev" > .suk-image
      echo "==> 已回滚到 $prev" >&2
      return 0
    fi
    sleep 2
  done
  echo "!! 回滚后仍未健康或镜像不符；停止服务等待人工复核" >&2
  stop_service
  return 1
}

echo "==> pull $IMAGE:$TAG"
docker pull "$IMAGE:$TAG"

# 关键：先按 tag 拉，再本地 retag latest。直接 pull latest 会拿到旧 manifest。
docker tag "$IMAGE:$TAG" "$IMAGE:latest"
target_id="$(docker image inspect "$IMAGE:$TAG" --format '{{.Id}}')"
docker compose up -d --force-recreate

deadline=$((SECONDS + HEALTH_TIMEOUT))
status=starting
while (( SECONDS < deadline )); do
  status="$(docker inspect -f '{{.State.Health.Status}}' suk 2>/dev/null || echo missing)"
  [[ "$status" == healthy ]] && break
  sleep 3
done

running_id="$(docker inspect -f '{{.Image}}' suk 2>/dev/null || true)"
if [[ "$status" == healthy && "$running_id" != "$target_id" ]]; then
  echo "!! 容器仍在跑旧镜像（$running_id），期望 $target_id" >&2
  status=stale-image
fi

if [[ "$status" != healthy ]]; then
  echo "!! 健康检查未通过（$status），最后 80 行日志：" >&2
  docker logs --tail 80 suk >&2 || true
  if ! rollback; then
    echo "!! 升级失败且无法安全回滚；服务已停止，请人工复核后再决定是否启动" >&2
  fi
  exit 1
fi

# 只有新版本健康后才推进 previous；失败时保留原来的 .suk-previous 语义。
if [[ -n "$prev" ]]; then
  printf '%s\n' "$prev" > .suk-previous
fi
printf '%s\n' "$TAG" > .suk-image
docker inspect -f '{{.Config.Image}} {{.Image}}' suk
echo "==> 升级完成：$TAG"
REMOTE

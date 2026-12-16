"""每日数据采集脚本：本地或 GitHub Actions 定时运行，把当天数据写入 cache/ 目录。

重点：涨停复盘(个股概念+原因)接口 GetPlateInfo_w38 仅返回最新交易日，
必须每天采集才能积累历史，错过无法补回。云端定时运行可摆脱"每天开电脑"。
"""
import datetime
import server


def main():
    today = datetime.datetime.now().strftime('%Y%m%d')
    print(f'[采集] 运行日期 {today}')

    # 1) 涨停复盘：个股概念 + 原因，仅当天可取，落盘按日期归档(不覆盖历史)
    fp = server.fetch_fupan_plate_map()
    plates = fp.get('plates') or {}
    reasons = fp.get('reasons') or {}
    print(f'[采集] 复盘日期={fp.get("date")} 概念={len(plates)} 原因={len(reasons)}')

    # 2) 当日涨停题材 kptt
    info = server.fetch_kptt(today)
    if info:
        server.write_kptt_cache(today, info)
        print(f'[采集] kptt {today} 板块数={len(info.get("ZhuShuList") or [])}')
    else:
        print(f'[采集] kptt {today} 无数据(非交易日或数据未就绪)')


if __name__ == '__main__':
    main()

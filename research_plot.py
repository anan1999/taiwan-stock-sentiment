"""Optional aggregate-only chart. Requires matplotlib, never reads article text."""
import json
from daily_common import ROOT

def plot_report(root=ROOT):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    report=json.loads((root/"watch_cache"/"research_report.json").read_bytes())
    risk=report["exploratory"]["risk"]
    a,b=risk["strategy_curve"],risk["benchmark_curve"]
    if not a:
        (root/"watch_cache"/"research_equity.png").unlink(missing_ok=True)
        return None
    if [x["date"] for x in a]!=[x["date"] for x in b]:
        raise ValueError("Plot dates differ")
    dates=[x["date"] for x in a]
    fig,axes=plt.subplots(2,1,figsize=(11,6),sharex=True,gridspec_kw={"height_ratios":[2,1]})
    try:
        for data,label,color in [(a,"Strategy after assumed costs","#125f56"),(b,"Same-horizon benchmark","#ac6b40")]:
            axes[0].plot(dates,[x["equity"] for x in data],label=label,color=color,linewidth=1.4)
        axes[0].axhline(1,color="#aab5b3",linewidth=.7)
        axes[0].set_title("Exploratory only | daily closing equity | not adjusted for dividends")
        axes[0].set_ylabel("Equity (initial = 1)")
        axes[0].legend(frameon=False)
        peak=1
        draws=[]
        for row in a:
            peak=max(peak,row["equity"])
            draws.append(100*(row["equity"]/peak-1))
        axes[1].fill_between(dates,draws,0,color="#c8624d",alpha=.45)
        axes[1].set_ylabel("Drawdown (%)")
        ticks=list(range(0,len(a),max(1,len(a)//6)))
        axes[1].set_xticks(ticks,[dates[i] for i in ticks])
        for ax in axes:
            ax.grid(alpha=.15)
        fig.tight_layout()
        dest=root/"watch_cache"/"research_equity.png"
        fig.savefig(dest,dpi=160)
        return dest
    finally:
        plt.close(fig)

if __name__=="__main__":
    print(plot_report())

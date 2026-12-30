"""Plot the measured scaling controls as a vector figure."""

import argparse
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

from .improvement_analysis import load


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('report',type=Path)
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    data=load(args.report)
    fig,axes=plt.subplots(1,2,figsize=(6.55,2.4),layout='constrained')
    styles=[('#174f80','o'),('#a33c21','s'),('#365c3b','^'),('#6b4675','D')]
    series=[
        [(p,[r['pairs'] for r in data['S1']],[r['times'][p] for r in data['S1']])
         for p in ('index','ASM','ACC','ANT')],
        [(label,[r['walks'] for r in rows],[r['times']['ANT'] for r in rows])
         for label,rows in ((family,[r for r in data['S2'] if r['high']==high])
                           for high,family in ((False,'2k walks'),(True,'k²+1 walks')))]
    ]
    for ax,lines in zip(axes,series):
        for (label,x,stats),(color,marker) in zip(lines,styles):
            center=[1000*r['median'] for r in stats]
            q1=[];q3=[]
            from statistics import quantiles
            for r in stats:
                a,_,b=quantiles(r['seconds'],n=4,method='inclusive')
                q1.append(1000*a)
                q3.append(1000*b)
            ax.plot(x,center,marker=marker,color=color,markersize=3.5,label=label,lw=1)
            ax.fill_between(x,q1,q3,color=color,alpha=.17,linewidth=0)
        ax.set(xscale='log',yscale='log',ylabel='Time (ms)')
        ax.tick_params(labelsize=8)
        ax.grid(which='major',alpha=.25)
        ax.legend(frameon=False,fontsize=8)
    axes[0].set_xlabel('(a) Distinct endpoint pairs')
    axes[1].set_xlabel('(b) Two-step walks')
    fig.savefig(args.output,metadata={'CreationDate':None})


if __name__=='__main__':
    main()

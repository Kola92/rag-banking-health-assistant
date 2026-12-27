// The app's mark: a document with a magnifier. Same artwork as app/icon.svg (the favicon).
export default function Logo({ size = 32 }: { size?: number }) {
	return (
		<svg width={size} height={size} viewBox='0 0 64 64' aria-hidden='true' className='shrink-0'>
			<defs>
				<linearGradient id='rag-logo-gradient' x1='0' y1='0' x2='1' y2='1'>
					<stop offset='0' stopColor='#0E7490' />
					<stop offset='1' stopColor='#22D3EE' />
				</linearGradient>
			</defs>
			<rect width='64' height='64' rx='14' fill='url(#rag-logo-gradient)' />
			<path d='M16 11h19l11 11v28a3 3 0 0 1-3 3H16a3 3 0 0 1-3-3V14a3 3 0 0 1 3-3z' fill='#fff' />
			<path d='M35 11v11h11' fill='#CFFAFE' />
			<path d='M19 27h14M19 34h10' stroke='#0E7490' strokeWidth='3.5' strokeLinecap='round' />
			<circle cx='40' cy='41' r='8' fill='#0A0F1E' stroke='#fff' strokeWidth='3' />
			<circle cx='40' cy='41' r='3.5' fill='none' stroke='#22D3EE' strokeWidth='2.5' />
			<path d='M46 47l6 6' stroke='#0A0F1E' strokeWidth='5' strokeLinecap='round' />
			<path d='M46 47l6 6' stroke='#fff' strokeWidth='2' strokeLinecap='round' />
		</svg>
	);
}

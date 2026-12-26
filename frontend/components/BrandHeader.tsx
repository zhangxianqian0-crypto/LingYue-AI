'use client';

import { ArrowLeft } from 'lucide-react';
import Link from 'next/link';
import { brand } from '@/config/brand';

export default function BrandHeader() {
  return (
    <header className="ly-subbar">
      <Link href="/" aria-label={brand.name + ' 创作首页'}><ArrowLeft size={15}/>返回创作首页</Link>
    </header>
  );
}
